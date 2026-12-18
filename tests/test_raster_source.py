from __future__ import annotations

import asyncio
import sys
from typing import TYPE_CHECKING, Any, TypeVar

import numpy as np
import pytest
import raster_expr as rx
from async_geotiff import GeoTIFF
from obstore.store import LocalStore
from raster_expr.client import Input, Program
from traitlets import TraitError

from lonboard import RasterLayer
from lonboard.layer._raster import _answer
from lonboard.raster import COGSource, EncodedImage
from lonboard.raster._drawing import Expression
from lonboard.raster._messages import (
    ArraysRequest,
    ImageRequest,
    TileIndex,
    TileRequest,
)
from tests.geotiff_files import gradient, masked_quarter, write_geotiff

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from async_geotiff import Tile

T = TypeVar("T")
"""The type of a tile of a layer."""


def open_geotiff(path: Path) -> GeoTIFF:
    return asyncio.run(GeoTIFF.open(path.name, store=LocalStore(path.parent)))


def open_source(path: Path) -> COGSource:
    return COGSource(open_geotiff(path))


def true_color(source: COGSource) -> rx.Color:
    """Return the first three bands of a source as a color.

    A band of a color is a `uint32`, so each band has a cast, which a band of a
    float needs.
    """
    red, green, blue = (band.astype("uint32") for band in source.to_expr())
    return rx.rgb(red, green, blue)


def input_of(source: COGSource) -> Input:
    """Return the one input of the true color of a source."""
    [image] = Program(true_color(source)).inputs.values()
    return image


def reply_of_first_tile(
    layer: RasterLayer[T],
    *,
    arrays: list[str] | None = None,
) -> tuple[dict[str, Any], list[memoryview], list[T]]:
    """Ask the layer for the first tile of its finest level, as the browser does.

    For an expression, the request names the arrays `arrays`, or else the arrays
    that the expression reads, as the page names the arrays of its shader. Return
    the reply, its buffers, and each tile that `_fetch_tile` fetched.
    """
    sent = []
    layer.send = lambda content, buffers=None: sent.append((content, buffers))

    fetched: list[T] = []
    source = layer._source

    # A source reads each tile with one method. A layer with no source has its own.
    if source is not None:
        fetch_named = source._fetch_tile

        async def fetch_and_keep(x: int, y: int, z: int, names: Sequence[str]) -> T:
            tile = await fetch_named(x, y, z, names)
            fetched.append(tile)
            return tile

        source._fetch_tile = fetch_and_keep  # type: ignore[method-assign]
    else:
        fetch_tile = layer._fetch_tile

        async def fetch_for_layer(x: int, y: int, z: int) -> T:
            tile = await fetch_tile(x=x, y=y, z=z)
            fetched.append(tile)
            return tile

        layer._fetch_tile = fetch_for_layer

    index = TileIndex(x=0, y=0, z=len(layer._tileset.levels) - 1)
    drawing = layer._drawing
    request: TileRequest
    if isinstance(drawing, Expression):
        names = drawing.program.inputs if arrays is None else arrays
        request = ArraysRequest(id="a-request", index=index, arrays=tuple(names))
    else:
        request = ImageRequest(id="a-request", index=index)

    asyncio.run(_answer(layer, request))
    [(content, buffers)] = sent
    return content["response"], buffers, fetched


def test_input_of_a_pixel_interleaved_file_has_the_bands_last(tmp_path):
    path = write_geotiff(tmp_path / "pixel.tif", gradient(3, 128, np.uint8))
    source = open_source(path)

    assert input_of(source).dims == (("y", rx.Y), ("x", rx.X), ("band", 3))


def test_input_of_a_band_separate_file_has_the_bands_first(tmp_path):
    data = gradient(3, 128, np.uint8)
    path = write_geotiff(tmp_path / "band.tif", data, interleave="band")
    source = open_source(path)

    assert input_of(source).dims == (("band", 3), ("y", rx.Y), ("x", rx.X))


def test_input_has_the_data_type_and_the_nodata_value_of_the_file(tmp_path):
    data = gradient(3, 128, np.uint16)
    path = write_geotiff(tmp_path / "nodata.tif", data, nodata=7)
    source = open_source(path)

    image = input_of(source)
    assert (image.dtype, image.nodata) == ("uint16", 7)


def test_a_source_has_the_length_of_its_bands(tmp_path):
    path = write_geotiff(tmp_path / "pixel.tif", gradient(3, 128, np.uint8))

    assert len(open_source(path)) == 3


def test_the_tileset_of_a_source_has_the_overviews_coarsest_first(tmp_path):
    path = write_geotiff(tmp_path / "pixel.tif", gradient(3, 128, np.uint8))
    tileset = open_source(path)._tileset

    assert [level.width for level in tileset.levels] == [32, 64, 128]
    assert [level.transform.a for level in tileset.levels] == pytest.approx(
        [0.04, 0.02, 0.01],
    )
    assert tileset.crs.to_epsg() == 4326


def test_indexing_and_unpacking_a_source_give_the_bands_of_its_input(tmp_path):
    path = write_geotiff(tmp_path / "pixel.tif", gradient(3, 128, np.uint8))
    source = open_source(path)
    red, green, blue = source

    colors = [
        rx.rgb(source[0], source[1], source[2]),
        rx.rgb(red, green, blue),
        rx.rgb(*source.to_expr()),
    ]
    shaders = {Program(color).compile().to_json() for color in colors}
    assert len(shaders) == 1


def test_the_inputs_of_two_sources_are_two_arrays(tmp_path):
    data = gradient(3, 128, np.uint8)
    first = open_source(write_geotiff(tmp_path / "first.tif", data))
    second = open_source(write_geotiff(tmp_path / "second.tif", data))
    first_red, _, _ = first.to_expr()
    second_red, _, _ = second.to_expr()

    program = Program(rx.rgb(first_red, second_red, first_red))
    assert len(program.inputs) == 2


def test_input_has_the_mask_of_a_file_with_an_internal_mask(tmp_path):
    data, mask = masked_quarter()
    path = write_geotiff(tmp_path / "masked.tif", data, mask=mask)
    source = open_source(path)

    assert input_of(source).mask is not None


def test_input_has_no_mask_for_a_file_with_no_internal_mask(tmp_path):
    path = write_geotiff(tmp_path / "pixel.tif", gradient(3, 128, np.uint8))
    source = open_source(path)

    assert input_of(source).mask is None


def test_the_inputs_of_two_sources_have_two_masks(tmp_path):
    data, mask = masked_quarter()
    first = open_source(write_geotiff(tmp_path / "first.tif", data, mask=mask))
    second = open_source(write_geotiff(tmp_path / "second.tif", data, mask=mask))
    first_red, _, _ = first.to_expr()
    second_red, _, _ = second.to_expr()

    program = Program(rx.rgb(first_red, second_red, first_red))
    assert len({image.mask for image in program.inputs.values()}) == 2


def test_a_file_whose_overviews_have_no_mask_is_refused(tmp_path):
    data, mask = masked_quarter()
    path = write_geotiff(
        tmp_path / "masked.tif",
        data,
        mask=mask,
        masked_overviews=False,
    )
    geotiff = open_geotiff(path)

    with pytest.raises(ValueError, match="its overviews 1, 2 have none"):
        COGSource(geotiff)


def test_a_file_of_int64_is_refused(tmp_path):
    path = write_geotiff(tmp_path / "int64.tif", gradient(1, 128, np.int64))
    geotiff = open_geotiff(path)

    with pytest.raises(ValueError, match="int64"):
        COGSource(geotiff)


def test_input_of_a_float64_file_is_float32(tmp_path):
    data = gradient(3, 128, np.float64)
    path = write_geotiff(tmp_path / "float64.tif", data, nodata=-9999.0)
    source = open_source(path)

    image = input_of(source)
    assert (image.dtype, image.nodata) == ("float32", -9999.0)


def test_nodata_value_that_float32_cannot_hold_gives_no_nodata_value(tmp_path):
    data = gradient(3, 128, np.float64)
    lowest = float(np.finfo(np.float64).min)
    path = write_geotiff(tmp_path / "float64.tif", data, nodata=lowest)
    source = open_source(path)

    # The value becomes an infinity in `float32`, as each pixel with it does. A
    # pixel that is not finite is not valid already, so the input needs no nodata
    # value for it.
    assert source._nodata == -np.inf
    assert input_of(source).nodata is None


def test_arrays_reply_of_a_float64_file_is_float32(tmp_path):
    # A tenth is not exact in `float32`, so the conversion changes each value.
    data = gradient(3, 128, np.float64) + 0.1
    path = write_geotiff(tmp_path / "float64.tif", data)
    source = open_source(path)
    layer = RasterLayer(source, render=true_color(source))

    response, buffers, [tile] = reply_of_first_tile(layer)
    assert response["arrays"] == [
        {
            "name": input_of(source).name,
            "dtype": "float32",
            "axes": ["y", "x", 3],
            "mask": None,
        },
    ]
    [image] = buffers
    pixels = np.transpose(tile.array.data, (1, 2, 0))
    assert pixels.dtype == np.float64
    assert np.array_equal(
        np.frombuffer(image, dtype=np.float32),
        pixels.astype(np.float32).ravel(),
    )


def test_an_interleaving_that_the_source_does_not_read_is_refused(
    tmp_path,
    monkeypatch,
):
    path = write_geotiff(tmp_path / "pixel.tif", gradient(3, 128, np.uint8))
    geotiff = open_geotiff(path)
    # Async-GeoTIFF has no file with another interleaving yet.
    monkeypatch.setattr(GeoTIFF, "interleaving", "TILE")

    with pytest.raises(ValueError, match="interleaving TILE"):
        COGSource(geotiff)


def test_shader_trait_holds_the_compiled_expression(tmp_path):
    path = write_geotiff(tmp_path / "pixel.tif", gradient(3, 128, np.uint8))
    source = open_source(path)
    color = true_color(source)

    layer = RasterLayer(source, render=color)
    assert layer._shader == Program(color).compile().to_json()


def test_render_of_a_source_must_be_a_color(tmp_path):
    path = write_geotiff(tmp_path / "pixel.tif", gradient(3, 128, np.uint8))
    source = open_source(path)
    red, _, _ = source.to_expr()

    with pytest.raises(TraitError, match=r"rx\.rgb"):
        RasterLayer(source, render=red.astype("float32"))


def test_a_geotiff_in_place_of_a_source_names_geotiff_source(tmp_path):
    path = write_geotiff(tmp_path / "pixel.tif", gradient(3, 128, np.uint8))
    geotiff = open_geotiff(path)
    color = true_color(COGSource(geotiff))

    with pytest.raises(TypeError, match=r"COGSource\(geotiff\)"):
        RasterLayer(geotiff, render=color)  # type: ignore[arg-type]


def test_from_geotiff_refuses_a_color(tmp_path):
    path = write_geotiff(tmp_path / "pixel.tif", gradient(3, 128, np.uint8))
    geotiff = open_geotiff(path)
    color = true_color(COGSource(geotiff))

    with pytest.raises(TraitError, match=r"RasterLayer\(COGSource\(geotiff\)"):
        RasterLayer.from_geotiff(geotiff, render=color)  # type: ignore[arg-type]


def test_from_geotiff_takes_a_callback(tmp_path):
    path = write_geotiff(tmp_path / "pixel.tif", gradient(3, 128, np.uint8))

    def render_tile(tile: Tile) -> EncodedImage | None:  # noqa: ARG001
        return None

    layer = RasterLayer.from_geotiff(open_geotiff(path), render=render_tile)
    assert layer._shader is None


def render_tile_as_its_size(tile: Tile) -> EncodedImage:
    """Return an image whose bytes are the size of the tile, as text."""
    size = f"{tile.array.width}x{tile.array.height}".encode()
    return EncodedImage(data=size, media_type="image/png")


def test_a_source_with_a_callback_replies_with_the_image_of_the_callback(tmp_path):
    path = write_geotiff(tmp_path / "pixel.tif", gradient(3, 128, np.uint8))
    layer = RasterLayer(open_source(path), render=render_tile_as_its_size)

    response, buffers, _ = reply_of_first_tile(layer)
    assert (response, buffers) == (
        {"type": "encoded-image", "media_type": "image/png"},
        [b"64x64"],
    )


def test_a_source_with_a_callback_has_no_shader(tmp_path):
    path = write_geotiff(tmp_path / "pixel.tif", gradient(3, 128, np.uint8))
    layer = RasterLayer(open_source(path), render=render_tile_as_its_size)

    assert layer._shader is None


def test_an_expression_with_no_raster_expr_says_how_to_install_it(
    tmp_path,
    monkeypatch,
):
    path = write_geotiff(tmp_path / "pixel.tif", gradient(3, 128, np.uint8))
    source = open_source(path)
    color = true_color(source)
    monkeypatch.setitem(sys.modules, "raster_expr", None)

    with pytest.raises(ImportError, match=r"pip install 'lonboard\[raster\]'"):
        source.to_expr()
    with pytest.raises(ImportError, match=r"pip install 'lonboard\[raster\]'"):
        RasterLayer(source, render=color)


def test_a_source_with_a_callback_needs_no_raster_expr(tmp_path, monkeypatch):
    path = write_geotiff(tmp_path / "pixel.tif", gradient(3, 128, np.uint8))
    source = open_source(path)
    monkeypatch.setitem(sys.modules, "raster_expr", None)

    layer = RasterLayer(source, render=render_tile_as_its_size)
    response, _, _ = reply_of_first_tile(layer)
    assert response["type"] == "encoded-image"


def test_arrays_reply_of_a_pixel_interleaved_file_has_no_copy(tmp_path):
    path = write_geotiff(tmp_path / "pixel.tif", gradient(3, 128, np.uint8))
    source = open_source(path)
    layer = RasterLayer(source, render=true_color(source))

    response, buffers, [tile] = reply_of_first_tile(layer)
    assert response == {
        "type": "arrays",
        "width": 64,
        "height": 64,
        "arrays": [
            {
                "name": input_of(source).name,
                "dtype": "uint8",
                "axes": ["y", "x", 3],
                "mask": None,
            },
        ],
    }
    [image] = buffers
    assert np.shares_memory(np.asarray(image), tile.array.data)


def test_arrays_reply_of_a_band_separate_file_has_no_copy(tmp_path):
    data = gradient(3, 128, np.uint8)
    path = write_geotiff(tmp_path / "band.tif", data, interleave="band")
    source = open_source(path)
    layer = RasterLayer(source, render=true_color(source))

    response, buffers, [tile] = reply_of_first_tile(layer)
    assert response["arrays"] == [
        {
            "name": input_of(source).name,
            "dtype": "uint8",
            "axes": [3, "y", "x"],
            "mask": None,
        },
    ]
    [image] = buffers
    assert np.shares_memory(np.asarray(image), tile.array.data)


def test_arrays_reply_has_the_mask_of_the_tile_with_no_copy(tmp_path):
    data, mask = masked_quarter()
    path = write_geotiff(tmp_path / "masked.tif", data, mask=mask)
    source = open_source(path)
    layer = RasterLayer(source, render=true_color(source))

    response, buffers, [tile] = reply_of_first_tile(layer)
    assert [array["mask"] for array in response["arrays"]] == [input_of(source).mask]
    [_, tile_mask] = buffers
    # The first tile is in the masked quarter, where each pixel is not valid.
    assert np.shares_memory(np.asarray(tile_mask), tile.array.mask)
    assert not np.asarray(tile_mask).any()


def test_an_expression_of_an_array_that_the_source_does_not_give_raises(tmp_path):
    path = write_geotiff(tmp_path / "pixel.tif", gradient(3, 128, np.uint8))
    source = open_source(path)
    other = rx.input("other", dtype="uint8")

    with pytest.raises(TraitError, match='reads the array "other"'):
        RasterLayer(source, render=rx.rgb(other, other, other))


def test_an_expression_of_two_sources_raises(tmp_path):
    data = gradient(3, 128, np.uint8)
    first = open_source(write_geotiff(tmp_path / "first.tif", data))
    second = open_source(write_geotiff(tmp_path / "second.tif", data))
    first_red, _, first_blue = first.to_expr()
    _, second_green, _ = second.to_expr()

    with pytest.raises(TraitError, match="reads the tiles of one source only"):
        RasterLayer(first, render=rx.rgb(first_red, second_green, first_blue))


@pytest.mark.parametrize(
    "parts",
    [
        # The bytes of a pixel-interleaved file are not in this order
        {"dims": [("band", 3), ("y", rx.Y), ("x", rx.X)]},
        {"nodata": 7, "dims": [("y", rx.Y), ("x", rx.X), ("band", 3)]},
        {"mask": "mask", "dims": [("y", rx.Y), ("x", rx.X), ("band", 3)]},
    ],
)
def test_an_expression_of_the_array_with_other_parts_raises(tmp_path, parts):
    path = write_geotiff(tmp_path / "pixel.tif", gradient(3, 128, np.uint8))
    source = open_source(path)
    red, green, blue = rx.input(input_of(source).name, dtype="uint8", **parts)

    with pytest.raises(TraitError, match="and the source gives it with"):
        RasterLayer(source, render=rx.rgb(red, green, blue))


def test_a_request_for_an_array_that_the_source_does_not_give_is_an_error(tmp_path):
    path = write_geotiff(tmp_path / "gradient.tif", gradient(3, 64, np.uint8))
    source = open_source(path)
    layer = RasterLayer(source, render=true_color(source))

    response, _, fetched = reply_of_first_tile(layer, arrays=["other"])

    assert 'The page asks for the array "other" of a tile' in response["error"]
    assert fetched == []


def test_two_sources_of_one_file_have_two_identifiers(tmp_path):
    path = write_geotiff(tmp_path / "gradient.tif", gradient(3, 64, np.uint8))
    first, second = open_source(path), open_source(path)

    assert first._id == first._id
    assert first._id != second._id


def test_a_layer_sends_the_identifier_of_its_source(tmp_path):
    path = write_geotiff(tmp_path / "gradient.tif", gradient(3, 64, np.uint8))
    source = open_source(path)
    layer = RasterLayer(source, render=true_color(source))

    assert layer.get_state()["_source_id"] == source._id

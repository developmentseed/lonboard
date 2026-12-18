"""A RasterLayer draws an expression of a GeoTIFF, which the browser runs on WebGPU."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import math
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from typing import TYPE_CHECKING, Any, TypeVar

import numpy as np
import pytest
import raster_expr as rx
from async_geotiff import GeoTIFF
from obstore.store import LocalStore
from PIL import Image
from test_utils import setup_map_widget

import lonboard
from lonboard import Map, RasterLayer
from lonboard.raster import COGSource
from tests.geotiff_files import (
    gradient,
    masked_quarter,
    pixel_names,
    stripes,
    write_geotiff,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Coroutine, Sequence
    from pathlib import Path

    from async_geotiff import Tile
    from numpy.typing import NDArray
    from playwright.sync_api import Locator, Page

    from lonboard.raster._source import TileArrays

T = TypeVar("T")

# The test files cover 2.56 degrees from (0, 0) to the south east. At zoom 7, the
# image is about 466 pixels wide on the map.
VIEW_STATE = {"longitude": 1.28, "latitude": -1.28, "zoom": 7}

# The distance from the center of the map to the center of a quarter of the image.
QUARTER_OFFSET_PX = 100

TILE_COLOR = (200, 0, 80)

TILE_COUNT = "(id) => window.__lonboardTileRunners?.get(id)?.tileCount ?? 0"

# Where the text of a shader that WebGPU refuses says to report it.
RASTER_EXPR_NEW_ISSUE = "https://github.com/developmentseed/raster-expr/issues/new"

# Read back the textures of each tile that deck.gl keeps, which are the bytes that
# the map draws, and return them in base64.
READ_TEXTURES = """
(id) => {
  const base64 = (bytes) => {
    let text = "";
    for (const byte of bytes) {
      text += String.fromCharCode(byte);
    }
    return btoa(text);
  };
  const tiles = window.__lonboardTileRunners.get(id).readTextures();
  return tiles.map(({ index, color, valid }) => ({
    ...index,
    color: base64(color),
    valid: base64(valid),
  }));
}
"""

# The text on the map of a layer whose WebGPU device is lost.
DEVICE_LOST = (
    "The browser lost the WebGPU device, and this layer draws no new tile until you "
    "show the map again."
)

# Lose the WebGPU device of the runner of a layer.
LOSE_DEVICE = "(id) => window.__lonboardTileRunners.get(id).device.destroy()"

# The side of an image whose last tiles of 64 pixels are 58 pixels, and whose tile
# of its coarsest level is 63 pixels: no edge tile is a multiple of 4 pixels.
EDGE_IMAGE_SIZE = 250

# The zoom where one pixel of a test file, 0.01 degrees, is about 58 pixels of the
# map.
PIXEL_ZOOM = 12

# Whether the buffer of the parameters of the runner in `window.__removedRunner` is
# destroyed. A write into a destroyed buffer is a validation error of WebGPU.
PROGRAM_DESTROYED = """
async () => {
  const { device, buffer } = window.__removedRunner.program.values;
  device.pushErrorScope("validation");
  device.queue.writeBuffer(buffer, 0, new Uint8Array(4));
  return (await device.popErrorScope()) !== null;
}
"""


def run(coroutine: Coroutine[Any, Any, T]) -> T:
    """Run a coroutine to its end, in a thread of its own.

    The test runs in the event loop of the kernel, where `asyncio.run` cannot run.
    """
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coroutine).result()


def before_each_fetch(
    layer: RasterLayer,
    before: Callable[[int, int, int], Coroutine[Any, Any, None]],
) -> None:
    """Make Python run `before` with the index of each tile before it fetches the tile.

    The layer fetches the tile of a callback, and its source fetches the arrays of a
    tile of an expression.
    """
    fetch_tile = layer._fetch_tile

    async def fetch(x: int, y: int, z: int) -> Any:
        await before(x, y, z)
        return await fetch_tile(x=x, y=y, z=z)

    layer._fetch_tile = fetch
    source = layer._source
    if source is None:
        return

    fetch_arrays = source._fetch_arrays

    async def fetch_named(
        x: int,
        y: int,
        z: int,
        names: Sequence[str],
    ) -> TileArrays:
        await before(x, y, z)
        return await fetch_arrays(x, y, z, names)

    source._fetch_arrays = fetch_named  # type: ignore[method-assign]


def count_requests(layer: RasterLayer) -> list[tuple[int, int, int]]:
    """Keep each tile that Python fetches for the layer, and return the list."""
    requests = []

    async def keep(x: int, y: int, z: int) -> None:
        requests.append((x, y, z))

    before_each_fetch(layer, keep)
    return requests


def open_source(path: Path) -> COGSource:
    geotiff = run(GeoTIFF.open(path.name, store=LocalStore(path.parent)))
    return COGSource(geotiff)


def true_color_layer(source: COGSource, **kwargs: Any) -> RasterLayer:
    red, green, blue = source.to_expr()
    return RasterLayer(source, render=rx.rgb(red, green, blue), **kwargs)


def show(
    page_session: Page,
    layer: RasterLayer,
    view_state: dict[str, float] = VIEW_STATE,
) -> tuple[Map, Locator]:
    m = Map(layer, view_state=view_state)
    # No basemap, so the only thing on the map is the raster tiles
    m.basemap = None
    return m, setup_map_widget(page_session, m)


def wait_for_tiles(page_session: Page, layer: RasterLayer) -> int:
    """Wait until the layer keeps tiles and loads none for 1 s, and return the count."""
    count, quiet_ms = 0, 0
    for _ in range(240):
        page_session.wait_for_timeout(250)
        current = page_session.evaluate(TILE_COUNT, layer.model_id)
        if current != count:
            count, quiet_ms = current, 0
        elif count > 0 and (quiet_ms := quiet_ms + 250) >= 1000:
            break
    return count


def wait_for_error(page_session: Page, layer: RasterLayer, text: str) -> str:
    """Wait until the text on the map of a layer has `text`, and return it all."""
    shown = ""
    for _ in range(80):
        shown = "".join(output["text"] for output in layer._error_output.outputs)
        if text in shown:
            break
        page_session.wait_for_timeout(250)
    return shown


def masked_quarter_layer(tmp_path: Path) -> RasterLayer:
    """Return a layer of the true color of a file with a masked quarter."""
    data, mask = masked_quarter()
    path = write_geotiff(tmp_path / "masked_quarter.tif", data, mask=mask)
    return true_color_layer(open_source(path))


def canvas_image(page_session: Page, canvas: Locator) -> Image.Image:
    """Return a screenshot of the map."""
    box = canvas.bounding_box()
    assert box is not None
    png = page_session.screenshot(clip=box)
    return Image.open(io.BytesIO(png)).convert("RGB")


def pixel_at(
    page_session: Page,
    canvas: Locator,
    dx: float,
    dy: float,
) -> tuple[int, int, int]:
    """Return the color of the map at `(dx, dy)` pixels from its center."""
    image = canvas_image(page_session, canvas)
    pixel = image.getpixel((image.width / 2 + dx, image.height / 2 + dy))
    assert isinstance(pixel, tuple)
    r, g, b = pixel
    return (r, g, b)


def color_matches(pixel: tuple[int, ...], expected: tuple[int, ...]) -> bool:
    return all(abs(a - b) <= 2 for a, b in zip(pixel, expected, strict=True))


def offset_on_map(
    column: float,
    row: float,
    view_state: dict[str, float],
) -> tuple[float, float]:
    """Return the offset in pixels from the center of the map of a point of a test file.

    A test file has its origin at (0, 0), and pixels of 0.01 degrees.
    """
    scale = 512 * 2 ** view_state["zoom"]

    def mercator(latitude: float) -> float:
        return math.log(math.tan(math.pi / 4 + math.radians(latitude) / 2))

    dx = (column * 0.01 - view_state["longitude"]) / 360 * scale
    dy = (
        -(mercator(-row * 0.01) - mercator(view_state["latitude"]))
        / (2 * math.pi)
        * scale
    )
    return dx, dy


def fetch(source: COGSource, x: int, y: int, z: int) -> Tile:
    return run(source._fetch_tile(x, y, z, source._names))


def true_color_of_tile(tile: Tile) -> tuple[NDArray[np.uint8], NDArray[np.uint8]]:
    """Return the true color of a tile and its validity, computed on the CPU."""
    red, green, blue = tile.array.data
    alpha = np.full_like(red, 255)
    rgba = np.stack([red, green, blue, alpha], axis=-1)
    assert tile.array.mask is not None
    valid = tile.array.mask.astype(np.uint8)
    return rgba, valid


def check_textures(
    page_session: Page,
    layer: RasterLayer,
    source: COGSource,
) -> int:
    """Check that the textures of each tile that the map keeps have the true color.

    Return the number of tiles.
    """
    tiles = page_session.evaluate(READ_TEXTURES, layer.model_id)
    for tile in tiles:
        rgba, valid = true_color_of_tile(fetch(source, tile["x"], tile["y"], tile["z"]))
        drawn_valid = np.frombuffer(base64.b64decode(tile["valid"]), np.uint8)
        drawn_rgba = np.frombuffer(base64.b64decode(tile["color"]), np.uint8)
        np.testing.assert_array_equal(drawn_valid.reshape(valid.shape), valid)
        np.testing.assert_array_equal(
            drawn_rgba.reshape(rgba.shape)[valid == 1],
            rgba[valid == 1],
        )
    return len(tiles)


@pytest.mark.usefixtures("solara_test")
def test_expression_of_a_geotiff_draws_its_tiles(page_session, tmp_path):
    data, mask = masked_quarter()
    path = write_geotiff(tmp_path / "masked_quarter.tif", data, mask=mask)
    source = open_source(path)
    red, _, blue = source.to_expr()
    # The bands of the file are 1 outside of the top left quarter.
    layer = RasterLayer(source, render=rx.rgb(red * 200, 0, blue * 80))
    _, canvas = show(page_session, layer)

    assert wait_for_tiles(page_session, layer) > 0
    pixel = pixel_at(page_session, canvas, QUARTER_OFFSET_PX, QUARTER_OFFSET_PX)
    assert color_matches(pixel, TILE_COLOR), (
        f"The bottom right quarter is {pixel}, expected {TILE_COLOR}"
    )


@pytest.mark.usefixtures("solara_test")
def test_masked_quarter_of_a_geotiff_is_transparent(page_session, tmp_path):
    data, mask = masked_quarter()
    path = write_geotiff(tmp_path / "masked_quarter.tif", data, mask=mask)
    source = open_source(path)
    red, _, blue = source.to_expr()
    # The bands of the masked quarter are 0, which this color draws as black.
    layer = RasterLayer(source, render=rx.rgb(red * 200, 0, blue * 80))
    _, canvas = show(page_session, layer)

    assert wait_for_tiles(page_session, layer) > 0
    # Left of the image, the map shows what is under it.
    background = pixel_at(page_session, canvas, -3 * QUARTER_OFFSET_PX, 0)
    assert not color_matches(background, (0, 0, 0))
    pixel = pixel_at(page_session, canvas, -QUARTER_OFFSET_PX, -QUARTER_OFFSET_PX)
    assert color_matches(pixel, background), (
        f"The masked quarter is {pixel}, expected the background {background}"
    )


@pytest.mark.usefixtures("solara_test")
@pytest.mark.parametrize("interleave", ["pixel", "band"])
def test_textures_of_each_tile_have_the_colors_of_the_reference(
    page_session,
    tmp_path,
    interleave,
):
    data = gradient(3, 256, np.uint8)
    _, mask = masked_quarter()
    path = write_geotiff(
        tmp_path / "gradient.tif",
        data,
        interleave=interleave,
        mask=mask,
    )
    source = open_source(path)
    layer = true_color_layer(source)
    show(page_session, layer)

    assert wait_for_tiles(page_session, layer) > 0
    assert check_textures(page_session, layer, source) > 0


@pytest.mark.usefixtures("solara_test")
@pytest.mark.parametrize("interleave", ["pixel", "band"])
def test_each_pixel_of_an_edge_tile_draws_where_it_is(
    page_session,
    tmp_path,
    interleave,
):
    data = pixel_names(EDGE_IMAGE_SIZE)
    mask = stripes(EDGE_IMAGE_SIZE)
    path = write_geotiff(
        tmp_path / "pixel_names.tif",
        data,
        interleave=interleave,
        mask=mask,
    )
    source = open_source(path)
    layer = true_color_layer(source)
    # The bottom right corner of the image, in its edge tiles.
    longitude, latitude = 2.455, -2.455
    view_state = {"longitude": longitude, "latitude": latitude, "zoom": PIXEL_ZOOM}
    _, canvas = show(page_session, layer, view_state)
    assert wait_for_tiles(page_session, layer) > 0

    image = canvas_image(page_session, canvas)

    def drawn_at(column: float, row: float) -> tuple[int, ...] | None:
        dx, dy = offset_on_map(column, row, view_state)
        x, y = image.width / 2 + dx, image.height / 2 + dy
        if not (0 <= x < image.width and 0 <= y < image.height):
            return None
        pixel = image.getpixel((x, y))
        assert isinstance(pixel, tuple)
        return pixel

    # Right of the image, the map shows what is under it.
    background = drawn_at(EDGE_IMAGE_SIZE + 3.5, 245.5)
    assert background is not None
    wrong = []
    checked = 0
    for row in range(238, EDGE_IMAGE_SIZE):
        for column in range(238, EDGE_IMAGE_SIZE):
            drawn = drawn_at(column + 0.5, row + 0.5)
            if drawn is None:
                continue
            checked += 1
            expected = (
                tuple(int(value) for value in data[:, row, column])
                if mask[row, column]
                else background
            )
            if not color_matches(drawn, expected):
                wrong.append(((row, column), drawn, expected))

    assert checked > 50
    assert wrong == [], wrong[:10]


@pytest.mark.usefixtures("solara_test")
def test_tiles_of_an_expression_are_not_fetched_again_on_rerender(
    page_session,
    tmp_path,
):
    path = write_geotiff(tmp_path / "gradient.tif", gradient(3, 256, np.uint8))
    layer = true_color_layer(open_source(path))

    requests = count_requests(layer)
    show(page_session, layer)
    assert wait_for_tiles(page_session, layer) > 0
    loaded = len(requests)

    # Re-renders the map, which must reuse the tiles it already has
    layer.opacity = 0.5
    page_session.wait_for_timeout(1500)

    assert len(requests) == loaded


@pytest.mark.usefixtures("solara_test")
@pytest.mark.parametrize(
    "limit",
    [
        {"max_cache_size": 4},
        # The memory of 4 tiles. A tile of the file has 64 by 64 pixels, and it keeps 3
        # bytes of its array and 5 bytes of its textures for each pixel.
        {"max_cache_byte_size": 4 * 64 * 64 * (3 + 5)},
    ],
    ids=["count", "bytes"],
)
def test_a_tile_that_the_map_drops_frees_its_textures_and_comes_back_with_no_request(
    page_session,
    tmp_path,
    limit,
):
    path = write_geotiff(tmp_path / "gradient.tif", gradient(3, 256, np.uint8))
    layer = true_color_layer(open_source(path), **limit)
    requests = count_requests(layer)
    m, _ = show(page_session, layer)
    # At zoom 7, the map shows the 16 tiles of the finest level.
    assert wait_for_tiles(page_session, layer) == 16

    # At zoom 3, the map shows the one tile of the coarsest level. At zoom 6 it
    # loads the 4 tiles of the middle level, and then drops the 16 tiles of the
    # finest level, which it does not show.
    m.set_view_state(zoom=3)
    page_session.wait_for_timeout(2000)
    m.set_view_state(zoom=6)
    page_session.wait_for_timeout(3000)

    assert page_session.evaluate(TILE_COUNT, layer.model_id) <= 5

    # The memory of the page has the arrays of the tiles that the map dropped.
    requested = len(requests)
    m.set_view_state(zoom=7)
    page_session.wait_for_timeout(1000)
    assert wait_for_tiles(page_session, layer) >= 16
    assert len(requests) == requested


@pytest.mark.usefixtures("solara_test")
def test_a_layer_that_leaves_the_map_destroys_its_program(page_session, tmp_path):
    path = write_geotiff(tmp_path / "gradient.tif", gradient(3, 256, np.uint8))
    layer = true_color_layer(open_source(path))
    m, _ = show(page_session, layer)
    assert wait_for_tiles(page_session, layer) > 0
    page_session.evaluate(
        "(id) => { window.__removedRunner = window.__lonboardTileRunners.get(id); }",
        layer.model_id,
    )
    assert not page_session.evaluate(PROGRAM_DESTROYED)

    m.layers = ()
    page_session.wait_for_timeout(2000)

    assert page_session.evaluate(PROGRAM_DESTROYED)


@pytest.mark.usefixtures("solara_test")
def test_a_layer_that_leaves_the_map_frees_its_tiles(page_session, tmp_path):
    path = write_geotiff(tmp_path / "gradient.tif", gradient(3, 256, np.uint8))
    layer = true_color_layer(open_source(path))
    m, _ = show(page_session, layer)
    assert wait_for_tiles(page_session, layer) > 0
    page_session.evaluate(
        "(id) => { window.__removedRunner = window.__lonboardTileRunners.get(id); }",
        layer.model_id,
    )

    m.layers = ()
    page_session.wait_for_timeout(2000)

    assert page_session.evaluate("() => window.__removedRunner.tileCount") == 0


@pytest.mark.usefixtures("solara_test")
def test_a_shader_that_webgpu_refuses_shows_its_error_on_the_map(
    page_session,
    tmp_path,
):
    layer = masked_quarter_layer(tmp_path)
    shader = json.loads(layer._shader)
    shader["wgsl"] += "\nfn broken() { undefined_function(); }\n"
    layer._shader = json.dumps(shader)
    show(page_session, layer)

    shown = wait_for_error(page_session, layer, "WebGPU rejected the compute shader")
    assert "WebGPU rejected the compute shader" in shown
    assert RASTER_EXPR_NEW_ISSUE in shown
    assert page_session.evaluate(TILE_COUNT, layer.model_id) == 0

    # The report for the issue: the versions from Python, and then the browser, the
    # GPU and the shader from the page. The WGSL has its line breaks.
    report = shown.split(RASTER_EXPR_NEW_ISSUE, 1)[1]
    assert f"Versions: lonboard {lonboard.__version__}, raster-expr " in report
    assert "\nBrowser: Mozilla/" in report
    assert "\nGPU: " in report
    assert f'"name":"{shader["inputs"][0]["name"]}"' in report
    assert f"\nWGSL:\n{shader['wgsl']}" in report


@pytest.mark.usefixtures("solara_test")
def test_a_shader_of_another_form_shows_the_error_of_the_runtime_on_the_map(
    page_session,
    tmp_path,
):
    layer = masked_quarter_layer(tmp_path)
    shader = json.loads(layer._shader)
    shader["output"] = "hsv"
    layer._shader = json.dumps(shader)
    show(page_session, layer)

    shown = wait_for_error(page_session, layer, "TypeError")
    assert 'TypeError: The output of the shader is "hsv"' in shown
    assert RASTER_EXPR_NEW_ISSUE not in shown
    assert "WGSL:" not in shown
    assert page_session.evaluate(TILE_COUNT, layer.model_id) == 0


@pytest.mark.usefixtures("solara_test")
@pytest.mark.parametrize(
    ("take_away", "cause"),
    [
        ("delete Navigator.prototype.gpu", "This browser has no WebGPU."),
        (
            "GPU.prototype.requestAdapter = async () => null",
            "This browser has WebGPU, but it found no GPU that it can use.",
        ),
    ],
)
def test_a_page_with_no_webgpu_shows_the_cause_on_the_map(
    page_session,
    tmp_path,
    take_away,
    cause,
):
    page_session.evaluate(f"() => {{ {take_away}; }}")
    layer = masked_quarter_layer(tmp_path)
    show(page_session, layer)

    assert cause in wait_for_error(page_session, layer, cause)
    assert page_session.evaluate(TILE_COUNT, layer.model_id) == 0


@pytest.mark.usefixtures("solara_test")
def test_an_error_of_each_tile_shows_one_time_on_the_map(page_session, tmp_path):
    path = write_geotiff(tmp_path / "gradient.tif", gradient(3, 256, np.uint8))
    source = open_source(path)
    layer = true_color_layer(source)
    # Each of the 16 tiles of the view gives the same error: Python sends the array
    # of the shader with another name.
    fetch_arrays = source._fetch_arrays

    async def fetch_misnamed(
        x: int,
        y: int,
        z: int,
        names: Sequence[str],
    ) -> TileArrays:
        tile = await fetch_arrays(x, y, z, names)
        arrays = tuple(replace(array, name="other") for array in tile.arrays)
        return replace(tile, arrays=arrays)

    source._fetch_arrays = fetch_misnamed  # type: ignore[method-assign]
    show(page_session, layer)

    error = f'The tile has no array "{source._name}"'
    wait_for_error(page_session, layer, error)
    page_session.wait_for_timeout(2000)

    [text] = [output["text"] for output in layer._error_output.outputs]
    assert f"Error: {error}" in text


@pytest.mark.usefixtures("solara_test")
def test_a_tile_that_the_map_aborts_shows_no_error(page_session, tmp_path):
    path = write_geotiff(tmp_path / "gradient.tif", gradient(3, 256, np.uint8))
    layer = true_color_layer(open_source(path))

    async def wait(_x: int, _y: int, _z: int) -> None:
        await asyncio.sleep(2)

    before_each_fetch(layer, wait)
    m, _ = show(page_session, layer)
    # The map aborts the tiles that it loads when the layer leaves it.
    page_session.wait_for_timeout(1000)
    m.layers = ()
    page_session.wait_for_timeout(3000)

    assert layer._error_output.outputs == ()


@pytest.mark.usefixtures("solara_test")
def test_a_lost_device_shows_one_text_and_loads_no_new_tile(page_session, tmp_path):
    path = write_geotiff(tmp_path / "gradient.tif", gradient(3, 256, np.uint8))
    layer = true_color_layer(open_source(path))
    requests = count_requests(layer)
    m, _ = show(page_session, layer)
    assert wait_for_tiles(page_session, layer) > 0

    page_session.evaluate(LOSE_DEVICE, layer.model_id)
    wait_for_error(page_session, layer, DEVICE_LOST)
    requested = len(requests)
    # At zoom 5, the map shows the tiles of another level.
    m.set_view_state(zoom=5)
    page_session.wait_for_timeout(2000)

    assert len(requests) == requested
    [text] = [output["text"] for output in layer._error_output.outputs]
    assert DEVICE_LOST in text


@pytest.mark.usefixtures("solara_test")
def test_a_layer_after_a_lost_device_draws_on_a_new_device(page_session, tmp_path):
    path = write_geotiff(tmp_path / "gradient.tif", gradient(3, 256, np.uint8))
    first = true_color_layer(open_source(path))
    m, _ = show(page_session, first)
    assert wait_for_tiles(page_session, first) > 0
    page_session.evaluate(LOSE_DEVICE, first.model_id)
    wait_for_error(page_session, first, DEVICE_LOST)

    second = true_color_layer(open_source(path))
    m.layers = (second,)

    assert wait_for_tiles(page_session, second) > 0

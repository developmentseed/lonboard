"""`XarraySource` of a Dataset: an array for each variable, by the name of the variable."""

from __future__ import annotations

from typing import TYPE_CHECKING

import numpy as np
import pytest
import raster_expr as rx
from raster_expr.client import Program

if TYPE_CHECKING:
    import xarray as xr
    from zarr.abc.store import ByteRequest
    from zarr.core.buffer import Buffer, BufferPrototype
else:
    xr = pytest.importorskip("xarray")

from lonboard import RasterLayer
from lonboard.raster import EncodedImage, XarraySource
from tests.test_raster_source import reply_of_first_tile
from tests.test_raster_xarray_source import (
    fetch,
    first_tile_arrays,
    global_da,
    gray,
    input_of,
)


def global_ds(**variables: xr.DataArray) -> xr.Dataset:
    """Return a Dataset of one degree pixels over the globe, with `a`, `rgb` and the variables `variables`.

    `a` is `global_da()`, and `rgb` has three bands of `uint8`.
    """
    da = global_da()
    rgb = xr.concat([da.astype("uint8") + band for band in range(3)], dim="band")
    return xr.Dataset({"a": da, "rgb": rgb, **variables})


# The variables


def test_a_variable_is_an_input_of_its_name():
    source = XarraySource(global_ds())

    assert input_of(source, "a").dims == (("y", rx.Y), ("x", rx.X))


def test_a_variable_of_bands_has_its_bands_first():
    source = XarraySource(global_ds())

    assert input_of(source, "rgb").dims == (("band", 3), ("y", rx.Y), ("x", rx.X))


def test_two_variables_are_two_inputs():
    source = XarraySource(global_ds())
    color = rx.rgb(
        source["a"].astype("uint32"),
        source["rgb"][1].astype("uint32"),
        source["rgb"][2].astype("uint32"),
    )

    assert len(Program(color).inputs) == 2


def test_a_variable_is_in_the_source_and_a_coordinate_is_not():
    source = XarraySource(global_ds())

    assert ("a" in source, "lat" in source) == (True, False)


def test_a_variable_of_no_dims_is_not_a_variable_of_the_source():
    # xarray decodes a grid mapping as a data variable, unless it decodes the data
    # with decode_coords="all".
    source = XarraySource(global_ds(spatial_ref=xr.DataArray(0)))

    assert "spatial_ref" not in source


def test_a_name_that_is_not_a_variable_lists_the_variables():
    source = XarraySource(global_ds())

    with pytest.raises(KeyError, match="'a', 'rgb'"):
        source["b"]


def test_variables_on_two_grids_are_refused_with_how_to_select_one():
    bounds = xr.DataArray(np.zeros((180, 2)), dims=("lat", "bnds"))

    with pytest.raises(ValueError, match=r"ds\[\['a'\]\]"):
        XarraySource(global_ds(lat_bnds=bounds))


def test_a_variable_of_another_dim_is_refused_with_how_to_select_it():
    with pytest.raises(ValueError, match=r"The variable 'a'.*\.isel\(time=0\)"):
        XarraySource(global_ds().expand_dims(time=2))


def test_a_dataset_with_no_variable_of_a_grid_is_refused():
    with pytest.raises(ValueError, match="no data variable with the dims"):
        XarraySource(xr.Dataset({"spatial_ref": 0}))


def test_a_name_that_is_not_a_string_is_refused():
    with pytest.raises(ValueError, match="not a string"):
        XarraySource(xr.Dataset({0: global_da()}))


# The calls of one array


@pytest.mark.parametrize(
    "call",
    [
        lambda source: source.to_expr(),
        lambda source: source[0],
        list,
        len,
    ],
    ids=["to_expr", "index", "unpack", "len"],
)
def test_a_source_of_a_dataset_names_the_index_of_a_variable(call):
    source = XarraySource(global_ds())

    with pytest.raises(TypeError, match=r"source\['a'\]"):
        call(source)


def test_a_source_of_a_data_array_has_no_variable_by_name():
    source = XarraySource(global_da().rename("a"))

    with pytest.raises(TypeError, match=r"XarraySource\(ds\)"):
        source["a"]


# The data types and the pixels that are not valid


def test_each_variable_has_its_data_type_and_nodata_value():
    source = XarraySource(global_ds(counts=global_da("uint16", _FillValue=7)))
    images = [input_of(source, name) for name in ("a", "counts")]

    assert [(image.dtype, image.nodata) for image in images] == [
        ("float32", None),
        ("uint16", 7),
    ]


def test_a_variable_that_the_browser_does_not_read_leaves_the_others():
    source = XarraySource(global_ds(counts=global_da("int64")))
    layer = RasterLayer(source, render=gray(source["a"]))

    assert layer._shader is not None


def test_dtype_casts_each_variable():
    source = XarraySource(global_ds(counts=global_da("int64")), dtype="float32")

    assert [input_of(source, name).dtype for name in ("rgb", "counts")] == [
        "float32",
        "float32",
    ]


def test_dtype_that_does_not_cast_a_variable_names_it():
    with pytest.raises(ValueError, match="the variable 'a' to int32"):
        XarraySource(global_ds(), dtype="int32")


# The grid and the CRS


def test_the_crs_of_the_attributes_of_a_dataset_is_the_crs_of_each_variable():
    ds = global_ds().rename(lat="y", lon="x")
    ds.attrs["proj:code"] = "EPSG:4269"

    assert XarraySource(ds)._tileset.crs.to_epsg() == 4269


def test_two_variables_of_two_crss_are_refused():
    ds = global_ds().rename(lat="y", lon="x")
    ds["a"].attrs["proj:code"] = "EPSG:4326"
    ds["rgb"].attrs["proj:code"] = "EPSG:4269"

    with pytest.raises(ValueError, match="two CRSs"):
        XarraySource(ds)


# The tiles


def test_a_tile_of_an_expression_reads_only_the_variables_that_it_reads():
    zarr = pytest.importorskip("zarr")
    reads = []

    class CountingStore(zarr.storage.MemoryStore):
        """A Zarr store in memory that keeps the key of each read."""

        async def get(
            self,
            key: str,
            prototype: BufferPrototype,
            byte_range: ByteRequest | None = None,
        ) -> Buffer | None:
            reads.append(key)
            return await super().get(key, prototype, byte_range)

    store = CountingStore()
    global_ds().to_zarr(store, consolidated=False)
    source = XarraySource(xr.open_zarr(store, consolidated=False, chunks=None))
    layer = RasterLayer(source, render=gray(source["a"]))
    reads.clear()

    reply_of_first_tile(layer)
    assert {key.split("/")[0] for key in reads} == {"a"}


def test_a_tile_of_an_expression_has_the_arrays_that_the_page_names():
    source = XarraySource(global_ds())
    layer = RasterLayer(source, render=gray(source["a"]))
    rgb = input_of(source, "rgb").name

    # The page names the arrays of its shader, which can be the shader of an older
    # value of `render`.
    response, _, _ = reply_of_first_tile(layer, arrays=[rgb])
    assert [array["name"] for array in response["arrays"]] == [rgb]


def test_an_expression_of_three_variables_has_three_arrays_in_a_tile():
    ds = global_ds(b=global_da() + 1, c=global_da() + 2)
    source = XarraySource(ds)
    red, green, blue = (source[name].astype("uint32") for name in ("a", "b", "c"))
    layer = RasterLayer(source, render=rx.rgb(red, green, blue))

    _, buffers, _ = reply_of_first_tile(layer)
    assert [np.frombuffer(buffer, "float32")[1] for buffer in buffers] == [1, 2, 3]


def test_a_callback_gets_the_window_of_each_variable():
    source = XarraySource(global_ds())

    assert list(fetch(source, 0, 0, 0).data_vars) == ["a", "rgb"]


def test_a_callback_of_a_dataset_draws_a_tile():
    def render(tile: xr.Dataset) -> EncodedImage:
        return EncodedImage(data=str(dict(tile.sizes)).encode(), media_type="image/png")

    layer = RasterLayer(XarraySource(global_ds()), render=render)

    response, buffers, _ = reply_of_first_tile(layer)
    assert (response["type"], buffers) == (
        "encoded-image",
        [b"{'lat': 180, 'lon': 360, 'band': 3}"],
    )


def test_the_arrays_of_a_tile_of_a_variable_have_its_values():
    source = XarraySource(global_ds())
    [array] = first_tile_arrays(source, "rgb").arrays

    np.testing.assert_array_equal(array.data, global_ds()["rgb"].values)

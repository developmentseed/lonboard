"""`XarraySource`: a DataArray as the source of a RasterLayer, for a color or a callback."""

from __future__ import annotations

import asyncio
import subprocess
import sys
from typing import TYPE_CHECKING, Any, TypeVar

import numpy as np
import pytest
import raster_expr as rx
from affine import Affine
from pyproj import CRS
from raster_expr.client import Input, Program

if TYPE_CHECKING:
    import xarray as xr
else:
    xr = pytest.importorskip("xarray")

from lonboard import RasterLayer
from lonboard._geoarrow.ops import Bbox
from lonboard.raster import EncodedImage, XarraySource
from tests.test_raster_source import reply_of_first_tile

if TYPE_CHECKING:
    from lonboard.raster._source._base import TileArrays

TileT = TypeVar("TileT", "xr.DataArray", "xr.Dataset")
"""The tile of a callback of a source: a DataArray or a Dataset."""


def global_da(dtype: str = "f4", **attrs: Any) -> xr.DataArray:
    """Return a DataArray of one degree pixels over the globe, north up."""
    data = np.arange(180 * 360).reshape(180, 360).astype(dtype)
    return xr.DataArray(
        data,
        coords={
            "lat": np.linspace(89.5, -89.5, 180),
            "lon": np.linspace(-179.5, 179.5, 360),
        },
        dims=("lat", "lon"),
        attrs=attrs,
    )


def band_da() -> xr.DataArray:
    """Return a DataArray of three bands of `uint8`, of 4 rows and 6 columns."""
    data = np.arange(3 * 4 * 6, dtype="u1").reshape(3, 4, 6)
    return xr.DataArray(
        data,
        coords={"y": [3.5, 2.5, 1.5, 0.5], "x": [0.5, 1.5, 2.5, 3.5, 4.5, 5.5]},
        dims=("band", "y", "x"),
        attrs={"proj:code": "EPSG:3857"},
    )


def fetch(source: XarraySource[TileT], x: int, y: int, z: int) -> TileT:
    """Return the tile of a callback at column `x` and row `y` of the level `z`."""
    return asyncio.run(source._fetch_tile(x, y, z))


def input_of(source: XarraySource[Any], name: str | None = None) -> Input:
    """Return the input of the variable `name` of the source, or of its one array, as a program reads it."""
    [input_name] = [
        input_name
        for input_name, array in source._arrays.items()
        if name is None or array.key == name
    ]
    image = source._input(input_name)
    assert image is not None
    return image


def first_tile_arrays(source: XarraySource[Any], name: str | None = None) -> TileArrays:
    """Return the arrays of the first tile of an expression of the variable `name`, or of the one array."""
    return asyncio.run(source._fetch_arrays(0, 0, 0, [input_of(source, name).name]))


def render_tile_as_its_shape(tile: xr.DataArray) -> EncodedImage:
    """Return an image whose bytes are the shape of the tile, as text."""
    shape = "x".join(str(size) for size in tile.shape).encode()
    return EncodedImage(data=shape, media_type="image/png")


def gray(plane: rx.Expr) -> rx.Color:
    """Return a plane of `(y, x)` as a gray color."""
    value = plane.astype("uint32")
    return rx.rgb(value, value, value)


# The grid


def test_the_tileset_has_the_grid_of_the_coordinates():
    source = XarraySource(global_da())
    [level] = source._tileset.levels

    assert (level.transform, level.width, level.height) == (
        Affine(1.0, 0.0, -180.0, 0.0, -1.0, 90.0),
        360,
        180,
    )


def test_the_crs_of_lat_lon_dims_is_wgs84():
    assert XarraySource(global_da())._tileset.crs.to_epsg() == 4326


def test_the_crs_of_a_cf_grid_mapping_is_the_crs_of_the_source():
    # As rioxarray.open_rasterio gives an array of a GeoTIFF: the bands, and the
    # grid mapping as the coordinate `spatial_ref`, which the encoding names.
    grid_mapping = CRS.from_epsg(3857)
    attrs = {**grid_mapping.to_cf(), "spatial_ref": grid_mapping.to_wkt()}
    da = band_da().assign_coords(spatial_ref=xr.DataArray(0, attrs=attrs))
    da.attrs = {}
    da.encoding["grid_mapping"] = "spatial_ref"

    assert XarraySource(da)._tileset.crs.to_epsg() == 3857


def test_the_bounds_and_the_center_are_in_wgs84():
    source = XarraySource(global_da())

    assert (source._bounds, source._center) == (
        Bbox(-180.0, -90.0, 180.0, 90.0),
        (0.0, 0.0),
    )


def test_an_ascending_y_gives_a_transform_that_goes_north():
    source = XarraySource(global_da().isel(lat=slice(None, None, -1)))

    assert source._tileset.levels[0].transform.e == 1.0


def test_a_transform_and_a_crs_place_an_array_with_no_coordinates():
    da = xr.DataArray(np.zeros((2, 2)), dims=("y", "x"))
    transform = Affine(10, 0, 300000, 0, -10, 4100040)
    source = XarraySource(da, crs="EPSG:32612", transform=transform)

    assert source._tileset.levels[0].transform == transform


def test_a_longitude_of_0_to_360_is_rolled():
    da = global_da().assign_coords(lon=np.arange(0.5, 360.0, 1.0))

    assert XarraySource(da)._tileset.levels[0].transform.c == -180.0


def test_a_transform_disables_the_roll():
    da = xr.DataArray(np.arange(800).reshape(2, 400), dims=("y", "x"))
    transform = Affine(0.9, 0.0, -180.0, 0.0, -1.0, 1.0)
    source = XarraySource(da, crs="EPSG:4326", transform=transform)

    assert fetch(source, 0, 0, 0).values[0, :3].tolist() == [0, 1, 2]


def test_a_value_that_is_not_a_dataset_or_a_data_array_is_refused():
    with pytest.raises(TypeError, match="Dataset or DataArray"):
        XarraySource(np.zeros((2, 2)))  # type: ignore[call-overload]


def test_a_dim_other_than_band_is_refused_with_how_to_select_it():
    da = global_da().expand_dims(time=2)

    with pytest.raises(ValueError, match=r"\.isel\(time=0\)"):
        XarraySource(da)


# The tiles


def test_a_tile_of_an_array_in_one_tile_is_the_whole_array():
    assert fetch(XarraySource(global_da()), 0, 0, 0).shape == (180, 360)


def test_a_tile_follows_the_chunks_and_an_edge_tile_is_smaller():
    source = XarraySource(global_da().chunk({"lat": 64, "lon": 64}))
    edge = fetch(source, 1, 0, 0)

    # A tile is four chunks of 64 pixels, so the second tile has the columns 256
    # to 360.
    assert (edge.shape, float(edge["lon"][0])) == ((180, 104), -179.5 + 256)


def test_a_tile_of_bands_keeps_the_band_dim():
    assert fetch(XarraySource(band_da()), 0, 0, 0).dims == ("band", "y", "x")


def test_an_array_of_one_level_has_a_default_min_zoom_for_its_small_pixels():
    dask = pytest.importorskip("dask.array")
    # 100,000 pixels of 10 m on each side, which a map zoomed out would ask for in
    # 40,000 tiles.
    da = xr.DataArray(dask.zeros((100_000, 100_000), chunks=4096), dims=("y", "x"))
    transform = Affine(10.0, 0.0, 300000.0, 0.0, -10.0, 4100000.0)
    source = XarraySource(da, crs="EPSG:32612", transform=transform)

    assert RasterLayer(source, render=render_tile_as_its_shape).min_zoom == 12


def test_a_min_zoom_of_the_caller_replaces_the_default():
    source = XarraySource(global_da())

    assert RasterLayer(source, render=gray(source.to_expr()), min_zoom=4).min_zoom == 4


# The input of an expression


def test_the_input_of_an_array_of_y_and_x_is_one_plane():
    source = XarraySource(global_da())

    assert input_of(source).dims == (("y", rx.Y), ("x", rx.X))


def test_the_input_of_an_array_of_bands_has_the_bands_first():
    source = XarraySource(band_da())

    assert input_of(source).dims == (("band", 3), ("y", rx.Y), ("x", rx.X))


def test_a_source_of_bands_unpacks_into_its_bands():
    red, green, blue = XarraySource(band_da())

    assert len(Program(rx.rgb(red, green, blue)).inputs) == 1


@pytest.mark.parametrize(
    ("dtype", "storage_type"),
    [
        ("int8", "int8"),
        ("int16", "int16"),
        ("int32", "int32"),
        ("uint8", "uint8"),
        ("uint16", "uint16"),
        ("uint32", "uint32"),
        ("float32", "float32"),
        ("float64", "float32"),
        (">f4", "float32"),
    ],
)
def test_the_arrays_of_a_tile_have_the_data_type_of_the_input(dtype, storage_type):
    source = XarraySource(global_da(dtype))
    tile = fetch(source, 0, 0, 0)
    [array] = first_tile_arrays(source).arrays

    assert (input_of(source).dtype, array.data.dtype, array.axes) == (
        storage_type,
        np.dtype(storage_type),
        ("y", "x"),
    )
    np.testing.assert_array_equal(array.data, tile.values.astype(storage_type))


def test_the_arrays_of_a_tile_of_bands_have_the_band_axis_first():
    [array] = first_tile_arrays(XarraySource(band_da())).arrays

    assert (array.axes, array.data.flags.c_contiguous) == ((3, "y", "x"), True)


@pytest.mark.parametrize("dtype", ["int64", "uint64"])
def test_a_data_type_with_no_form_on_the_gpu_names_dtype(dtype):
    source = XarraySource(global_da(dtype))

    with pytest.raises(ValueError, match=r"dtype='float32', or dtype='int32'"):
        source.to_expr()


def test_a_datetime_array_says_to_draw_it_with_a_callback():
    da = global_da().copy(data=np.full((180, 360), np.datetime64("2026-01-01")))

    with pytest.raises(ValueError, match="render callback"):
        XarraySource(da).to_expr()


@pytest.mark.parametrize("dtype", ["float32", "int32"])
def test_dtype_casts_each_tile_of_int64(dtype):
    source = XarraySource(global_da("int64"), dtype=dtype)
    [array] = first_tile_arrays(source).arrays

    assert (input_of(source).dtype, array.data.dtype) == (dtype, np.dtype(dtype))


def test_a_tile_with_a_value_that_int32_does_not_hold_names_float32():
    source = XarraySource(global_da("int64") + 2**40, dtype="int32")

    with pytest.raises(ValueError, match="dtype='float32'"):
        first_tile_arrays(source)


def test_dtype_does_not_cast_a_float_to_an_integer():
    with pytest.raises(ValueError, match="does not cast the data type float32"):
        XarraySource(global_da(), dtype="int32")


def test_dtype_is_a_data_type_of_an_expression():
    with pytest.raises(ValueError, match="dtype must be a data type of an expression"):
        XarraySource(global_da("int64"), dtype="int64")  # type: ignore[arg-type]


# The pixels that are not valid


def test_a_float_array_has_no_nodata_value():
    # A pixel that is not finite, such as NaN, is not valid already.
    assert input_of(XarraySource(global_da())).nodata is None


@pytest.mark.parametrize("name", ["_FillValue", "missing_value"])
def test_a_fill_value_of_the_attributes_is_the_nodata_value(name):
    source = XarraySource(global_da("uint16", **{name: 7}))

    assert input_of(source).nodata == 7


def test_two_equal_fill_values_are_one_nodata_value():
    source = XarraySource(global_da("int16", _FillValue=-9999, missing_value=-9999))

    assert input_of(source).nodata == -9999


def test_two_fill_values_are_refused_with_how_to_decode_them():
    source = XarraySource(global_da("int16", _FillValue=-9999, missing_value=-1))

    with pytest.raises(ValueError, match="mask_and_scale=True"):
        source.to_expr()


def test_a_nan_fill_value_gives_no_nodata_value():
    assert input_of(XarraySource(global_da(_FillValue=np.nan))).nodata is None


def test_the_fill_value_of_float64_gets_the_cast_of_the_pixels():
    source = XarraySource(global_da("float64", _FillValue=0.1))

    assert input_of(source).nodata == float(np.float32(0.1))


def test_a_valid_range_gives_no_nodata_value():
    source = XarraySource(global_da("int16", valid_range=[0, 100]))

    assert input_of(source).nodata is None


def test_a_fill_value_that_xarray_decodes_is_nan_in_the_tile():
    zarr = pytest.importorskip("zarr")
    store = zarr.storage.MemoryStore()
    data = global_da("uint8").where(lambda da: da != 255, 0).astype("uint8")
    data[0, 0] = 255
    data.to_dataset(name="v").to_zarr(store, encoding={"v": {"_FillValue": 255}})
    decoded = xr.open_zarr(store, chunks=None)["v"]
    source = XarraySource(decoded)
    [array] = first_tile_arrays(source).arrays

    # xarray makes the fill value NaN, and the array `float32`.
    assert (input_of(source).nodata, array.data.dtype) == (None, np.float32)
    assert np.isnan(array.data[0, 0])


def test_the_fill_value_of_a_zarr_array_is_not_a_nodata_value():
    zarr = pytest.importorskip("zarr")
    store = zarr.storage.MemoryStore()
    root = zarr.open_group(store, mode="w", zarr_format=3)
    lat, lon = np.linspace(1.5, -1.5, 4), np.linspace(-3.5, 3.5, 8)
    for name, values in {"lat": lat, "lon": lon}.items():
        root.create_array(name, data=values, dimension_names=(name,))

    # The second chunk is never stored, so its elements read as the fill value.
    v = root.create_array(
        "v",
        shape=(4, 8),
        chunks=(4, 4),
        dtype="uint8",
        fill_value=0,
        dimension_names=("lat", "lon"),
    )
    v[:, :4] = np.arange(16, dtype="uint8").reshape(4, 4)
    source = XarraySource(xr.open_zarr(store, consolidated=False, chunks=None)["v"])
    [array] = first_tile_arrays(source).arrays

    assert input_of(source).nodata is None
    assert (array.data[0, 0], array.data[0, 4]) == (0, 0)


# A layer of the source


def test_a_layer_of_a_color_replies_with_the_arrays_of_a_tile():
    source = XarraySource(global_da("uint8"))
    layer = RasterLayer(source, render=gray(source.to_expr()))

    response, buffers, _ = reply_of_first_tile(layer)
    assert response == {
        "type": "arrays",
        "width": 360,
        "height": 180,
        "arrays": [
            {"name": input_of(source).name, "dtype": "uint8", "axes": ["y", "x"]},
        ],
        "masks": [],
    }
    np.testing.assert_array_equal(
        np.asarray(buffers[0]),
        global_da("uint8").values.ravel(),
    )


def test_a_layer_of_a_callback_replies_with_the_image_of_the_callback():
    layer = RasterLayer(XarraySource(band_da()), render=render_tile_as_its_shape)

    response, buffers, _ = reply_of_first_tile(layer)
    assert (response["type"], buffers) == ("encoded-image", [b"3x4x6"])


def test_a_callback_draws_a_data_type_with_no_form_on_the_gpu():
    source = XarraySource(global_da("int64"))
    layer = RasterLayer(source, render=render_tile_as_its_shape)

    response, buffers, _ = reply_of_first_tile(layer)
    assert (response["type"], buffers) == ("encoded-image", [b"180x360"])


def test_a_callback_needs_no_raster_expr(monkeypatch):
    source = XarraySource(global_da())
    monkeypatch.setitem(sys.modules, "raster_expr", None)

    layer = RasterLayer(source, render=render_tile_as_its_shape)
    response, _, _ = reply_of_first_tile(layer)
    assert response["type"] == "encoded-image"


# The optional packages


def test_a_source_with_no_xarray_says_how_to_install_it(monkeypatch):
    monkeypatch.setitem(sys.modules, "xarray", None)

    with pytest.raises(ImportError, match=r"pip install 'lonboard\[xarray\]'"):
        XarraySource(np.zeros((2, 2)))  # type: ignore[call-overload]


def test_lonboard_imports_with_no_xarray():
    # A module of `None` raises an `ImportError` at its import, as a package that
    # is not installed does.
    code = (
        "import sys; sys.modules['xarray'] = None; "
        "import lonboard; from lonboard.raster import XarraySource"
    )

    # The command is the code of this test, and no input from outside.
    subprocess.run([sys.executable, "-c", code], check=True)  # noqa: S603

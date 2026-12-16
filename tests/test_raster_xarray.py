"""The grid of an xarray DataArray: dims, transform, CRS, tiles, zoom and loading."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any, Literal

import numpy as np
import pytest
from affine import Affine
from pyproj import CRS

if TYPE_CHECKING:
    import xarray as xr
else:
    xr = pytest.importorskip("xarray")

from lonboard.raster import AffineLevel, XarraySource
from lonboard.raster._source._xarray_grid import (
    WindowLoader,
    chunk_tile_size,
    coordinate_transform,
    default_min_zoom,
    find_crs,
    level_for,
    roll_longitude,
    spatial_dims,
    wgs84_bounds,
)

if TYPE_CHECKING:
    from numpy.typing import ArrayLike


def _da(  # noqa: PLR0913
    lat: ArrayLike,
    lon: ArrayLike,
    *,
    dims: tuple[str, str] = ("lat", "lon"),
    attrs: dict[str, Any] | None = None,
    lat_attrs: dict[str, Any] | None = None,
    lon_attrs: dict[str, Any] | None = None,
) -> xr.DataArray:
    """Return a `float32` DataArray of zeros on the coordinates `lat` and `lon`."""
    lat, lon = np.asarray(lat), np.asarray(lon)
    data = np.zeros((len(lat), len(lon)), dtype="f4")
    da = xr.DataArray(
        data,
        coords={dims[0]: lat, dims[1]: lon},
        dims=dims,
        attrs=attrs or {},
    )
    if lat_attrs:
        da[dims[0]].attrs.update(lat_attrs)
    if lon_attrs:
        da[dims[1]].attrs.update(lon_attrs)
    return da


def _with_grid_mapping(
    da: xr.DataArray,
    crs: str,
    *,
    name: str = "spatial_ref",
) -> xr.DataArray:
    """Return `da` with the CF grid mapping of `crs` as the coordinate `name`.

    The attrs are those that rioxarray writes: the attrs of `pyproj.CRS.to_cf`, and
    the WKT as `spatial_ref`.
    """
    grid_mapping = CRS.from_user_input(crs)
    attrs = {**grid_mapping.to_cf(), "spatial_ref": grid_mapping.to_wkt()}
    return da.assign_coords({name: xr.DataArray(0, attrs=attrs)})


def _zarr_with_grid_mapping(
    *,
    decode_coords: bool | Literal["coordinates", "all"],
) -> xr.Dataset:
    """Return a Dataset of the array `v` with a CF grid mapping, from a Zarr store that xarray writes.

    xarray reads the store with `decode_coords`.
    """
    zarr = pytest.importorskip("zarr")
    store = zarr.storage.MemoryStore()
    da = _with_grid_mapping(_da([1.0, 0.0], [0.0, 1.0], dims=("y", "x")), "EPSG:32612")
    da.encoding["grid_mapping"] = "spatial_ref"
    da.to_dataset(name="v").to_zarr(store)
    return xr.open_zarr(store, chunks=None, decode_coords=decode_coords)


def test_spatial_dims_are_last_two():
    da = xr.DataArray(np.zeros((3, 4, 5)), dims=("band", "y", "x"))
    assert spatial_dims(da) == ("y", "x")


def test_spatial_dims_rejects_four_dims():
    da = xr.DataArray(np.zeros((2, 3, 4, 5)), dims=("time", "band", "y", "x"))
    with pytest.raises(ValueError, match=r"\.isel\(time=0\)"):
        spatial_dims(da)


def test_spatial_dims_rejects_a_first_dim_that_is_not_band():
    da = xr.DataArray(np.zeros((2, 4, 5)), dims=("time", "y", "x"))
    with pytest.raises(ValueError, match=r"\.isel\(time=0\)"):
        spatial_dims(da)


def test_spatial_dims_rejects_bands_after_the_spatial_dims():
    da = xr.DataArray(np.zeros((4, 5, 3)), dims=("y", "x", "band"))
    with pytest.raises(ValueError, match=r"\.transpose\('band', \.\.\.\)"):
        spatial_dims(da)


def test_spatial_dims_rejects_lon_lat_order():
    da = _da([0.5, -0.5], [0.5, 1.5, 2.5]).transpose("lon", "lat")
    with pytest.raises(ValueError, match="transpose"):
        spatial_dims(da)


def test_coordinate_transform_north_up():
    da = _da(np.linspace(89.5, -89.5, 180), np.linspace(-179.5, 179.5, 360))
    assert coordinate_transform(da, "lat", "lon") == Affine(
        1.0,
        0.0,
        -180.0,
        0.0,
        -1.0,
        90.0,
    )


def test_coordinate_transform_south_up_and_descending_x():
    da = _da(np.array([0.5, 1.5, 2.5]), np.array([2.5, 1.5, 0.5]))
    assert coordinate_transform(da, "lat", "lon") == Affine(
        -1.0,
        0.0,
        3.0,
        0.0,
        1.0,
        0.0,
    )


def test_coordinate_transform_rejects_irregular():
    da = _da(np.array([0.0, 1.0, 3.0]), np.array([0.0, 1.0, 2.0]))
    with pytest.raises(ValueError, match="'lat' is not evenly spaced"):
        coordinate_transform(da, "lat", "lon")


def test_coordinate_transform_rejects_missing_coordinate():
    da = xr.DataArray(np.zeros((2, 2)), dims=("y", "x"))
    with pytest.raises(ValueError, match="'y'"):
        coordinate_transform(da, "y", "x")


def test_coordinate_transform_accepts_float32_tenth_degree():
    lat = (89.95 - np.arange(1800) * 0.1).astype("f4")
    lon = (np.arange(3600) * 0.1 - 179.95).astype("f4")
    da = xr.DataArray(
        np.zeros((1800, 3600), "f4"),
        coords={"lat": lat, "lon": lon},
        dims=("lat", "lon"),
    )
    t = coordinate_transform(da, "lat", "lon")
    assert t.a == pytest.approx(0.1, rel=1e-4)
    assert t.c == pytest.approx(-180.0, abs=1e-3)


def test_find_crs_geozarr_code():
    da = _da([1.0, 0.0], [0.0, 1.0], dims=("y", "x"), attrs={"proj:code": "EPSG:32612"})
    assert find_crs(da).to_epsg() == 32612


def test_find_crs_geozarr_projjson():
    da = _da(
        [1.0, 0.0],
        [0.0, 1.0],
        dims=("y", "x"),
        attrs={"proj:projjson": CRS.from_epsg(3857).to_json_dict()},
    )
    assert find_crs(da).to_epsg() == 3857


def test_find_crs_geographic_names():
    da = _da([1.0, 0.0], [0.0, 1.0], dims=("latitude", "longitude"))
    assert find_crs(da).to_epsg() == 4326


def test_find_crs_geographic_units():
    da = _da(
        [1.0, 0.0],
        [0.0, 1.0],
        dims=("y", "x"),
        lat_attrs={"units": "degrees_north"},
        lon_attrs={"units": "degrees_east"},
    )
    assert find_crs(da).to_epsg() == 4326


def test_find_crs_no_hit():
    with pytest.raises(ValueError, match="crs="):
        find_crs(_da([1.0, 0.0], [0.0, 1.0], dims=("y", "x")))


def test_find_crs_cf_grid_mapping_that_the_encoding_names():
    # As rioxarray writes a CRS, and as xarray reads one with decode_coords="all".
    da = _with_grid_mapping(_da([1.0, 0.0], [0.0, 1.0], dims=("y", "x")), "EPSG:32612")
    da.encoding["grid_mapping"] = "spatial_ref"
    assert find_crs(da).to_epsg() == 32612


def test_find_crs_cf_grid_mapping_that_the_attrs_name():
    # As GDAL names the grid mapping of a projection in a netCDF file.
    da = _with_grid_mapping(
        _da([1.0, 0.0], [0.0, 1.0], dims=("y", "x")),
        "EPSG:32612",
        name="transverse_mercator",
    )
    da.attrs["grid_mapping"] = "transverse_mercator"
    assert find_crs(da).to_epsg() == 32612


def test_find_crs_cf_spatial_ref_that_no_grid_mapping_names():
    # As each level of the multiscale DEM of the example has it.
    da = _with_grid_mapping(_da([1.0, 0.0], [0.0, 1.0], dims=("y", "x")), "EPSG:32612")
    assert find_crs(da).to_epsg() == 32612


def test_find_crs_cf_before_the_names_of_longitude_and_latitude():
    da = _with_grid_mapping(_da([1.0, 0.0], [0.0, 1.0]), "EPSG:4269")
    assert find_crs(da).to_epsg() == 4269


def test_find_crs_geozarr_and_cf_that_state_one_crs():
    da = _da([1.0, 0.0], [0.0, 1.0], dims=("y", "x"), attrs={"proj:code": "EPSG:4326"})
    assert find_crs(_with_grid_mapping(da, "OGC:CRS84")).to_epsg() == 4326


def test_find_crs_geozarr_and_cf_that_state_two_crss_names_crs():
    da = _da([1.0, 0.0], [0.0, 1.0], dims=("y", "x"), attrs={"proj:code": "EPSG:32612"})
    with pytest.raises(ValueError, match=r"two CRSs.*crs="):
        find_crs(_with_grid_mapping(da, "EPSG:32613"))


def test_find_crs_grid_mapping_that_is_not_a_coordinate_names_decode_coords():
    da = _da([1.0, 0.0], [0.0, 1.0], dims=("y", "x"), attrs={"grid_mapping": "crs"})
    with pytest.raises(ValueError, match="decode_coords='all'"):
        find_crs(da)


def test_find_crs_grid_mapping_with_no_crs_names_crs():
    # As each level of the DEM has a coordinate `crs` with no attrs.
    da = _da([1.0, 0.0], [0.0, 1.0], dims=("y", "x"), attrs={"grid_mapping": "crs"})
    with pytest.raises(ValueError, match=r"gives no CRS.*crs="):
        find_crs(da.assign_coords(crs=0))


def test_find_crs_of_a_zarr_store_that_xarray_reads_with_decode_coords_all():
    da = _zarr_with_grid_mapping(decode_coords="all")["v"]
    assert find_crs(da).to_epsg() == 32612


def test_find_crs_of_a_zarr_store_that_xarray_reads_by_default_names_decode_coords():
    # xarray keeps the grid mapping as a data variable, outside the DataArray.
    with pytest.raises(ValueError, match="decode_coords='all'"):
        find_crs(_zarr_with_grid_mapping(decode_coords=True)["v"])


def test_a_source_of_a_dataset_that_xarray_reads_by_default_finds_its_grid_mapping():
    source = XarraySource(_zarr_with_grid_mapping(decode_coords=True))
    assert source._tileset.crs.to_epsg() == 32612


def test_roll_longitude():
    da = _da(np.array([0.5, -0.5]), np.array([0.5, 90.5, 180.5, 270.5]))
    rolled = roll_longitude(da, "lon")
    assert rolled["lon"].values.tolist() == [-179.5, -89.5, 0.5, 90.5]


def test_roll_longitude_noop():
    da = _da(np.array([0.5, -0.5]), np.array([-90.0, 0.0, 90.0]))
    assert roll_longitude(da, "lon") is da


def test_roll_longitude_ignores_dim_without_coordinate():
    da = xr.DataArray(np.arange(800).reshape(2, 400), dims=("y", "x"))
    assert roll_longitude(da, "x") is da


def test_roll_longitude_keeps_region_across_180():
    # Centers 170.5..189.5: rolling would split the grid, so it is left alone.
    da = _da(np.array([0.5, -0.5]), np.arange(170.5, 190.0, 1.0))
    assert roll_longitude(da, "lon") is da


def test_tile_size_without_chunks():
    assert chunk_tile_size(_da([1.0, 0.0], [0.0, 1.0]), "lat", "lon") == (512, 512)


def test_tile_size_from_dask_chunks():
    dask = pytest.importorskip("dask.array")
    da = xr.DataArray(dask.zeros((400, 600), chunks=(300, 128)), dims=("y", "x"))
    assert chunk_tile_size(da, "y", "x") == (256, 300)


def test_tile_size_irregular_dask_chunks_fall_back():
    dask = pytest.importorskip("dask.array")
    da = xr.DataArray(
        dask.zeros((400, 600), chunks=((100, 300), (600,))),
        dims=("y", "x"),
    )
    # Irregular y chunks fall back to 512; the single regular x chunk is kept.
    assert chunk_tile_size(da, "y", "x") == (600, 512)


def test_tile_size_from_zarr_store_chunks():
    zarr = pytest.importorskip("zarr")
    store = zarr.storage.MemoryStore()
    ds = xr.Dataset({"v": (("y", "x"), np.zeros((8, 8), "f4"))})
    ds.to_zarr(store, encoding={"v": {"chunks": (4, 8)}})
    lazy = xr.open_zarr(store, chunks=None)["v"]
    # 8 px chunks become 256 px tiles (32 chunks); 4 px chunks likewise
    assert chunk_tile_size(lazy, "y", "x") == (256, 256)


def test_tile_size_oversized_chunk_falls_back():
    dask = pytest.importorskip("dask.array")
    da = xr.DataArray(dask.zeros((4000, 4000), chunks=(4000, 512)), dims=("y", "x"))
    assert chunk_tile_size(da, "y", "x") == (512, 512)


def test_level_for_sizes():
    da = _da(np.linspace(89.5, -89.5, 180), np.linspace(-179.5, 179.5, 360))
    level = level_for(da, "lat", "lon", Affine(1, 0, -180, 0, -1, 90), (512, 256))
    assert (level.width, level.height, level.tile_width, level.tile_height) == (
        360,
        180,
        512,
        256,
    )


def test_wgs84_bounds_projected():
    level = AffineLevel(
        Affine(10.0, 0.0, 300000.0, 0.0, -10.0, 4100040.0),
        10980,
        10980,
        512,
        512,
    )
    b = wgs84_bounds(level, CRS.from_epsg(32612))
    assert b.minx == pytest.approx(-113.2, abs=0.2)
    assert b.maxy == pytest.approx(37.05, abs=0.1)


def test_default_min_zoom_small_global_array_is_zero():
    level = AffineLevel(Affine(1, 0, -180, 0, -1, 90), 360, 180, 512, 512)
    assert default_min_zoom(level, 111319.49, 0.0) == 0


def test_default_min_zoom_large_array():
    # 10 m pixels: a 512 px tile is 5120 m; a quarter of that on screen is
    # 40 m per CSS pixel, which is zoom ceil(log2(156543.03 / 40)) = 12 at the
    # equator.
    level = AffineLevel(
        Affine(10.0, 0.0, 0.0, 0.0, -10.0, 0.0),
        100000,
        100000,
        512,
        512,
    )
    assert default_min_zoom(level, 1.0, 0.0) == 12


class _Stub:
    """A window whose loads are recorded, so the loader's path choice is visible."""

    def __init__(self, *, async_raises: bool) -> None:
        self.async_raises = async_raises
        self.calls: list[str] = []

    async def load_async(self) -> _Stub:
        self.calls.append("async")
        if self.async_raises:
            raise NotImplementedError
        return self

    def load(self) -> _Stub:
        self.calls.append("sync")
        return self


def test_loader_uses_load_async():
    loader = WindowLoader(use_async=True)
    stub = _Stub(async_raises=False)
    assert asyncio.run(loader.load(stub)) is stub  # type: ignore[arg-type]
    assert stub.calls == ["async"]


def test_loader_falls_back_to_thread_permanently():
    loader = WindowLoader(use_async=True)
    first, second = _Stub(async_raises=True), _Stub(async_raises=True)
    asyncio.run(loader.load(first))  # type: ignore[arg-type]
    asyncio.run(loader.load(second))  # type: ignore[arg-type]
    assert first.calls == ["async", "sync"]
    assert second.calls == ["sync"]


def test_loader_thread_path_for_dask():
    loader = WindowLoader(use_async=False)
    stub = _Stub(async_raises=False)
    asyncio.run(loader.load(stub))  # type: ignore[arg-type]
    assert stub.calls == ["sync"]

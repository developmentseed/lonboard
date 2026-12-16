"""`XarraySource.from_datatree`: a GeoZarr multiscale tree as the source of a RasterLayer."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING, Any

import numpy as np
import pytest
from affine import Affine
from pyproj import CRS

if TYPE_CHECKING:
    import xarray as xr
else:
    xr = pytest.importorskip("xarray")

from lonboard import RasterLayer
from lonboard.raster import XarraySource
from tests.test_raster_source import reply_of_first_tile
from tests.test_raster_xarray_source import (
    fetch,
    first_tile_arrays,
    global_da,
    gray,
    input_of,
)


def levels_of(da: xr.DataArray) -> dict[str, xr.Dataset]:
    """Return two levels of `da`, by their groups: `0` is `da`, and `1` has pixels of two by two of `da`.

    Each level has the data variables `v` and `w`.
    """
    fine = xr.Dataset({"v": da, "w": da + 1})
    return {"0": fine, "1": fine.coarsen(lat=2, lon=2).mean().astype(da.dtype)}


def multiscale_tree(
    levels: dict[str, xr.Dataset],
    *,
    layout: list[dict[str, Any]] | None = None,
    **attrs: Any,
) -> xr.DataTree:
    """Return a multiscale tree of `levels`, by the path of the group of each.

    The layout names the groups in the order of `levels`, and the root has the CRS
    `EPSG:4326`, unless `layout` or `attrs` give others.
    """
    items = [{"asset": name} for name in levels] if layout is None else layout
    root = xr.Dataset(
        attrs={"proj:code": "EPSG:4326", "multiscales": {"layout": items}, **attrs},
    )
    return xr.DataTree.from_dict({"/": root, **levels})


def global_tree(**attrs: Any) -> xr.DataTree:
    """Return a tree of two levels over the globe, of one and two degree pixels."""
    return multiscale_tree(levels_of(global_da()), **attrs)


def no_coordinates(levels: dict[str, xr.Dataset]) -> dict[str, xr.Dataset]:
    """Return `levels` with no coordinates."""
    return {name: level.drop_vars(["lat", "lon"]) for name, level in levels.items()}


def zarr_tree(chunks: dict[str, tuple[int, int]]) -> xr.DataTree:
    """Return `global_tree()` as xarray opens it from a Zarr store, with `chunks` by level."""
    zarr = pytest.importorskip("zarr")
    store = zarr.storage.MemoryStore()
    for name, level in levels_of(global_da()).items():
        level.to_zarr(
            store,
            group=name,
            mode="a",
            encoding={"v": {"chunks": chunks[name]}},
        )
    zarr.open_group(store, mode="a").attrs.update(global_tree().attrs)
    return xr.open_datatree(store, engine="zarr", chunks=None)


# The levels


def test_the_tileset_of_a_tree_has_each_level_coarsest_first():
    source = XarraySource.from_datatree(global_tree())

    assert [
        (level.transform, level.width, level.height) for level in source._tileset.levels
    ] == [
        (Affine(2.0, 0.0, -180.0, 0.0, -2.0, 90.0), 180, 90),
        (Affine(1.0, 0.0, -180.0, 0.0, -1.0, 90.0), 360, 180),
    ]


def test_a_tile_comes_from_the_level_of_its_z():
    source = XarraySource.from_datatree(global_tree())

    assert [fetch(source, 0, 0, z)["v"].shape for z in (0, 1)] == [
        (90, 180),
        (180, 360),
    ]


def test_the_array_of_a_name_is_the_variable_of_the_name_in_each_level():
    levels = levels_of(global_da())
    source = XarraySource.from_datatree(multiscale_tree(levels))
    [array] = first_tile_arrays(source, "w").arrays

    # The first tile is of the coarsest level, the group `1`.
    np.testing.assert_array_equal(array.data, levels["1"]["w"].values)


def test_the_spatial_transform_of_the_layout_places_a_level():
    transforms = [
        Affine(10, 0, 300000, 0, -10, 4100040),
        Affine(20, 0, 300000, 0, -20, 4100040),
    ]
    layout = [
        {"asset": "0", "spatial:transform": list(transforms[0])[:6]},
        {"asset": "1", "spatial:transform": list(transforms[1])[:6]},
    ]
    levels = no_coordinates(levels_of(global_da()))
    tree = multiscale_tree(levels, layout=layout, **{"proj:code": "EPSG:32612"})
    source = XarraySource.from_datatree(tree)

    assert [level.transform for level in source._tileset.levels] == transforms[::-1]


def test_each_level_of_a_zarr_tree_has_the_tile_size_of_its_chunks():
    tree = zarr_tree({"0": (90, 90), "1": (45, 45)})
    source = XarraySource.from_datatree(tree)

    # A tile is a whole number of chunks of at least 256 pixels: three chunks of 90
    # pixels, and six of 45.
    assert [level.tile_width for level in source._tileset.levels] == [270, 270]


def test_a_tile_of_a_zarr_tree_has_the_values_of_its_level():
    source = XarraySource.from_datatree(zarr_tree({"0": (90, 90), "1": (45, 45)}))

    # The first tile of the finest level has its 180 rows and its first 270 columns.
    np.testing.assert_array_equal(
        fetch(source, 0, 0, 1)["v"].values,
        global_da().values[:, :270],
    )


def test_a_tile_of_a_tree_with_dask_chunks_is_computed():
    pytest.importorskip("dask")
    tree = global_tree().chunk({"lat": 64, "lon": 64})
    source = XarraySource.from_datatree(tree)

    assert fetch(source, 0, 0, 1)["v"].chunks is None


def test_a_layer_of_a_tree_has_the_min_zoom_of_its_coarsest_level():
    dask = pytest.importorskip("dask.array")
    # Pixels of 10 m, whose one level would give the layer a `min_zoom` of 12, and
    # a coarse level of pixels of 100 km in one tile.
    fine = xr.DataArray(dask.zeros((100_000, 100_000), chunks=4096), dims=("y", "x"))
    coarse = xr.DataArray(np.zeros((10, 10)), dims=("y", "x"))
    layout = [
        {
            "asset": "0",
            "spatial:transform": [10.0, 0.0, 300000.0, 0.0, -10.0, 4100000.0],
        },
        {
            "asset": "1",
            "spatial:transform": [100000.0, 0.0, 300000.0, 0.0, -100000.0, 4100000.0],
        },
    ]
    levels = {"0": fine.to_dataset(name="v"), "1": coarse.to_dataset(name="v")}
    tree = multiscale_tree(levels, layout=layout, **{"proj:code": "EPSG:32612"})
    source = XarraySource.from_datatree(tree)

    assert RasterLayer(source, render=gray(source["v"])).min_zoom == 0


# The CRS


@pytest.mark.parametrize(
    ("root", "group", "dims", "epsg"),
    [
        # The GeoZarr attributes of the root apply to each level.
        ({"proj:code": "EPSG:32612"}, {}, ("y", "x"), 32612),
        # The group of a level can give them too.
        ({}, {"proj:code": "EPSG:32612"}, ("y", "x"), 32612),
        # Else the CRS comes from the array of a level, as for a DataArray.
        ({}, {}, ("lat", "lon"), 4326),
    ],
    ids=["root", "group", "dims"],
)
def test_the_crs_of_a_tree_comes_from_its_attributes_or_its_dims(
    root,
    group,
    dims,
    epsg,
):
    levels = levels_of(global_da())
    levels = {
        name: level.rename(dict(zip(("lat", "lon"), dims, strict=True)))
        for name, level in levels.items()
    }
    levels["0"].attrs.update(group)
    tree = multiscale_tree(levels)
    tree.attrs = {"multiscales": tree.attrs["multiscales"], **root}

    assert XarraySource.from_datatree(tree)._tileset.crs.to_epsg() == epsg


def test_crs_replaces_the_crs_of_the_attributes_of_a_tree():
    source = XarraySource.from_datatree(global_tree(), crs="EPSG:4269")

    assert source._tileset.crs.to_epsg() == 4269


@pytest.mark.parametrize(
    "decode_coords",
    [
        # xarray decodes the grid mapping as a coordinate with decode_coords="all".
        "all",
        # By default, it keeps it as a data variable, which `grid_mapping` names.
        True,
    ],
)
def test_a_tree_with_no_geozarr_attributes_takes_the_grid_mapping_of_a_level(
    decode_coords,
):
    grid_mapping = CRS.from_epsg(32612)
    attrs = {**grid_mapping.to_cf(), "spatial_ref": grid_mapping.to_wkt()}
    levels = {}
    for name, level in levels_of(global_da()).items():
        projected = level.rename(lat="y", lon="x")
        projected["spatial_ref"] = xr.DataArray(0, attrs=attrs)
        for variable in ("v", "w"):
            projected[variable].attrs["grid_mapping"] = "spatial_ref"
        if decode_coords == "all":
            projected = projected.set_coords("spatial_ref")
        levels[name] = projected
    tree = multiscale_tree(levels)
    tree.attrs = {"multiscales": tree.attrs["multiscales"]}

    assert XarraySource.from_datatree(tree)._tileset.crs.to_epsg() == 32612


def test_a_tree_with_no_crs_names_crs():
    levels = {
        name: level.rename(lat="y", lon="x")
        for name, level in levels_of(global_da()).items()
    }
    tree = multiscale_tree(levels)
    tree.attrs = {"multiscales": tree.attrs["multiscales"]}

    with pytest.raises(ValueError, match="crs="):
        XarraySource.from_datatree(tree)


# The input of an expression


def test_the_input_of_a_tree_has_the_data_type_of_its_levels():
    source = XarraySource.from_datatree(multiscale_tree(levels_of(global_da("uint16"))))

    assert input_of(source, "v").dtype == "uint16"


def test_dtype_casts_each_tile_of_a_tree():
    tree = multiscale_tree(levels_of(global_da("int64")))
    source = XarraySource.from_datatree(tree, dtype="float32")
    [array] = first_tile_arrays(source, "v").arrays

    assert (input_of(source, "v").dtype, array.data.dtype) == (
        "float32",
        np.dtype("float32"),
    )


def test_a_fill_value_of_the_levels_is_the_nodata_value():
    levels = levels_of(global_da("int16"))
    for level in levels.values():
        level["v"].attrs["_FillValue"] = -9999
    source = XarraySource.from_datatree(multiscale_tree(levels))

    assert input_of(source, "v").nodata == -9999


# A layer of a tree


def test_a_layer_of_a_color_replies_with_the_arrays_of_a_tile_of_the_finest_level():
    source = XarraySource.from_datatree(multiscale_tree(levels_of(global_da("uint8"))))
    layer = RasterLayer(source, render=gray(source["v"]))

    response, _, _ = reply_of_first_tile(layer)
    assert (response["type"], response["width"], response["height"]) == (
        "arrays",
        360,
        180,
    )


# The trees that the source refuses


def test_a_data_tree_in_the_constructor_names_from_datatree():
    with pytest.raises(TypeError, match=r"XarraySource\.from_datatree"):
        XarraySource(global_tree())  # type: ignore[call-overload]


def test_from_datatree_refuses_a_data_array_with_how_to_make_its_source():
    with pytest.raises(TypeError, match=r"XarraySource\(data\)"):
        XarraySource.from_datatree(global_da())  # type: ignore[arg-type]


def test_a_tree_with_no_multiscales_layout_names_the_convention():
    tree = global_tree()
    tree.attrs = {"proj:code": "EPSG:4326"}

    with pytest.raises(ValueError, match="multiscales"):
        XarraySource.from_datatree(tree)


@pytest.mark.parametrize("asset", ["", "/0", 0])
def test_an_asset_that_is_not_a_path_from_the_root_is_refused(asset):
    tree = multiscale_tree(levels_of(global_da()), layout=[{"asset": asset}])

    with pytest.raises(ValueError, match="path of a group"):
        XarraySource.from_datatree(tree)


def test_an_asset_that_the_tree_does_not_have_is_refused():
    tree = multiscale_tree(
        levels_of(global_da()),
        layout=[{"asset": "0"}, {"asset": "2"}],
    )

    with pytest.raises(ValueError, match="'2'"):
        XarraySource.from_datatree(tree)


def test_an_asset_of_an_array_is_refused_with_how_a_level_is_a_group():
    tree = multiscale_tree(
        levels_of(global_da()),
        layout=[{"asset": "0/v"}, {"asset": "1/v"}],
    )

    with pytest.raises(ValueError, match="each level of a tree is a group"):
        XarraySource.from_datatree(tree)


def test_a_name_that_is_not_a_variable_of_a_tree_lists_its_variables():
    source = XarraySource.from_datatree(global_tree())

    with pytest.raises(KeyError, match="'v', 'w'"):
        source["DEM"]


def test_a_coordinate_is_not_a_variable_of_a_tree():
    assert "lat" not in XarraySource.from_datatree(global_tree())


def test_a_level_with_other_variables_is_refused():
    levels = levels_of(global_da())
    levels["1"] = levels["1"][["v"]]

    with pytest.raises(ValueError, match="has the variables 'v', and the level '0'"):
        XarraySource.from_datatree(multiscale_tree(levels))


def test_a_level_of_other_dims_is_refused():
    levels = levels_of(global_da())
    levels["1"] = levels["1"].expand_dims(band=3)

    with pytest.raises(ValueError, match="the dims"):
        XarraySource.from_datatree(multiscale_tree(levels))


def test_a_level_of_other_bands_is_refused():
    levels = levels_of(global_da())
    levels = {
        "0": levels["0"].expand_dims(band=3),
        "1": levels["1"].expand_dims(band=4),
    }

    with pytest.raises(ValueError, match="4 bands"):
        XarraySource.from_datatree(multiscale_tree(levels))


def test_a_level_of_another_data_type_is_refused():
    levels = levels_of(global_da())
    levels["1"] = levels["1"].astype("float64")

    with pytest.raises(ValueError, match="data type float64"):
        XarraySource.from_datatree(multiscale_tree(levels))


def test_a_level_of_another_missing_value_is_refused():
    levels = levels_of(global_da("int16"))
    levels["0"]["v"].attrs["_FillValue"] = -9999
    levels["1"]["v"].attrs["_FillValue"] = -1

    with pytest.raises(ValueError, match="missing values"):
        XarraySource.from_datatree(multiscale_tree(levels))


def test_a_level_with_no_spatial_transform_and_no_coordinates_names_spatial_transform():
    tree = multiscale_tree(no_coordinates(levels_of(global_da())))

    with pytest.raises(ValueError, match="spatial:transform"):
        XarraySource.from_datatree(tree)


def test_a_spatial_transform_of_other_than_six_numbers_is_refused():
    layout = [
        {
            "asset": "0",
            "spatial:transform": [1.0, 0.0, -180.0, 0.0, -1.0, 90.0, 0.0, 0.0, 1.0],
        },
    ]
    tree = multiscale_tree(no_coordinates(levels_of(global_da())), layout=layout)

    with pytest.raises(ValueError, match="six numbers"):
        XarraySource.from_datatree(tree)


def test_a_spatial_transform_of_a_registration_other_than_pixel_is_refused():
    layout = [{"asset": "0", "spatial:transform": [1.0, 0.0, -180.0, 0.0, -1.0, 90.0]}]
    tree = multiscale_tree(
        no_coordinates(levels_of(global_da())),
        layout=layout,
        **{"spatial:registration": "node"},
    )

    with pytest.raises(ValueError, match="registration 'node'"):
        XarraySource.from_datatree(tree)


def test_two_levels_of_one_pixel_size_are_refused():
    tree = multiscale_tree(
        levels_of(global_da()),
        layout=[{"asset": "0"}, {"asset": "0"}],
    )

    with pytest.raises(ValueError, match="different pixel sizes"):
        XarraySource.from_datatree(tree)


def test_a_tree_with_no_xarray_says_how_to_install_it(monkeypatch):
    monkeypatch.setitem(sys.modules, "xarray", None)

    with pytest.raises(ImportError, match=r"pip install 'lonboard\[xarray\]'"):
        XarraySource.from_datatree(None)  # type: ignore[arg-type]

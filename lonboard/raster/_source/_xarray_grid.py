"""The grid of xarray data: its dims, variables, transform, CRS, tiles and loading.

`XarraySource` builds its tileset with these functions. A function of the grid
takes one array or one `Dataset`, and the levels of a multiscale tree use them
too. `multiscale_levels` reads the levels of a tree.
"""

from __future__ import annotations

import asyncio
import math
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, TypeVar

import numpy as np
from pyproj import CRS
from pyproj.exceptions import CRSError

from lonboard._geoarrow.ops import Bbox
from lonboard._geoarrow.ops.reproject import TransformerFromCRS
from lonboard.raster._models import AffineLevel

if TYPE_CHECKING:
    from collections.abc import Callable, Hashable, Mapping

    import xarray as xr
    from affine import Affine


BAND_DIM = "band"
"""The name of the dim of the bands of a `(band, y, x)` array."""

XarrayData = TypeVar("XarrayData", "xr.DataArray", "xr.Dataset")
"""A `DataArray` or a `Dataset`, which a function of the grid returns as it takes it."""


def spatial_dims(
    da: xr.DataArray,
    *,
    subject: str = "The DataArray",
) -> tuple[Hashable, Hashable]:
    """Return the `(y, x)` dims of `da`: its last two.

    The dims of `da` are `(y, x)` or `(band, y, x)`. Each other dim must be
    selected away first. `subject` names `da` in an error.
    """
    if not (da.ndim == 2 or (da.ndim == 3 and da.dims[0] == BAND_DIM)):
        raise _dims_err(da, subject)

    y_dim, x_dim = da.dims[-2], da.dims[-1]
    if _is_axis(da, y_dim, _LON_NAMES, "degrees_east") and _is_axis(
        da,
        x_dim,
        _LAT_NAMES,
        "degrees_north",
    ):
        raise ValueError(
            f"The last two dims {(y_dim, x_dim)} look like (longitude, latitude); "
            f"XarraySource expects (y, x). Transpose with "
            f".transpose(..., {x_dim!r}, {y_dim!r}).",
        )

    return y_dim, x_dim


def _dims_err(da: xr.DataArray, subject: str) -> ValueError:
    """Return the error of an array whose dims are not `(y, x)` or `(band, y, x)`."""
    message = (
        f"{subject} has the dims {tuple(da.dims)}, and XarraySource takes an array "
        "with the dims (y, x) or (band, y, x)."
    )
    others = [dim for dim in da.dims[:-2] if dim != BAND_DIM]
    if BAND_DIM in da.dims[-2:]:
        message += (
            f" Put the dim {BAND_DIM!r} first, with .transpose({BAND_DIM!r}, ...)."
        )
    elif others:
        message += (
            f" Select one value of each other dim first, such as .isel({others[0]}=0)."
        )

    return ValueError(message)


def _is_regular(values: np.ndarray, step: float) -> bool:
    """Whether `values` are evenly spaced by `step`, within the precision of their dtype."""
    diffs = np.diff(values.astype("f8"))
    atol = abs(step) * 1e-6
    if np.issubdtype(values.dtype, np.floating):
        # float32 coordinates carry about seven digits, so a 0.1 degree step at
        # longitude 179 is only exact to 1e-5 or so.
        atol = max(atol, 8 * np.finfo(values.dtype).eps * float(np.abs(values).max()))
    return bool(np.allclose(diffs, step, rtol=1e-6, atol=atol))


def dataset_variables(
    ds: xr.Dataset,
    *,
    where: str = "the Dataset",
) -> dict[str, xr.DataArray]:
    """Return the variables of a source of `ds`, by their names.

    A variable of a source is a data variable with two dims or more, and each one
    has the spatial dims of the others. A data variable with fewer dims is not a
    variable of a source, such as a grid mapping that xarray did not decode as a
    coordinate. `where` names `ds` in an error.
    """
    variables: dict[str, xr.DataArray] = {}
    for name, da in ds.data_vars.items():
        if da.ndim < 2:
            continue

        # A source of a Dataset takes an integer as a band of an array, and a
        # string as the name of a variable. A name is a value of the Dataset, so
        # its error is a `ValueError`.
        if not isinstance(name, str):
            raise ValueError(  # noqa: TRY004
                f"The data variable {name!r} of {where} has a name that is not a string. Rename it, such as with ds.rename({{{name!r}: 'name'}}).",
            )

        dims = spatial_dims(da, subject=f"The variable {name!r} of {where}")
        if variables:
            first, first_da = next(iter(variables.items()))
            first_dims = spatial_dims(first_da)
            if dims != first_dims:
                raise ValueError(
                    f"The variables {first!r} and {name!r} of {where} have the spatial dims {first_dims} and {dims}, and the arrays of a source are on one grid. Select the variables of one grid first, such as ds[[{first!r}]].",
                )

        variables[name] = da

    if not variables:
        names = ", ".join(map(repr, ds.data_vars)) or "none"
        raise ValueError(
            f"{where[0].upper()}{where[1:]} has no data variable with the dims (y, x) or (band, y, x). Its data variables are {names}.",
        )

    return variables


def _regular_step(da: xr.DataArray | xr.Dataset, dim: Hashable) -> float:
    """Return the spacing of the 1-D coordinate on `dim`; raise if it is missing or uneven."""
    if dim not in da.coords:
        raise ValueError(
            f"Coordinate {dim!r} is missing. XarraySource needs 1-D coordinates on "
            "the spatial dims; pass transform= to give the grid directly.",
        )

    values = np.asarray(da[dim].values)
    if values.ndim != 1 or len(values) < 2:
        raise ValueError(
            f"Coordinate {dim!r} must be 1-D with at least two values to find the "
            "pixel size; pass transform= to give the grid directly.",
        )

    step = float((float(values[-1]) - float(values[0])) / (len(values) - 1))
    if not _is_regular(values, step):
        diffs = np.diff(values.astype("f8"))
        raise ValueError(
            f"Coordinate {dim!r} is not evenly spaced (spacing ranges from "
            f"{diffs.min()} to {diffs.max()}). XarraySource needs a regular grid; "
            "pass transform= or resample.",
        )

    return step


def coordinate_transform(
    da: xr.DataArray | xr.Dataset,
    y_dim: Hashable,
    x_dim: Hashable,
) -> Affine:
    """Return the pixel-edge to CRS affine from the cell-center coordinates of `da`."""
    from affine import Affine

    step_y = _regular_step(da, y_dim)
    step_x = _regular_step(da, x_dim)
    x0 = float(da[x_dim].values[0]) - step_x / 2
    y0 = float(da[y_dim].values[0]) - step_y / 2
    return Affine(step_x, 0.0, x0, 0.0, step_y, y0)


def geozarr_crs(node: xr.DataArray | xr.Dataset | xr.DataTree) -> CRS | None:
    """Return the CRS from GeoZarr `proj:code`, `proj:wkt2` or `proj:projjson` attrs."""
    attrs = node.attrs
    if "proj:code" in attrs:
        return CRS.from_user_input(attrs["proj:code"])
    if "proj:wkt2" in attrs:
        return CRS.from_wkt(attrs["proj:wkt2"])
    if "proj:projjson" in attrs:
        return CRS.from_json_dict(attrs["proj:projjson"])
    return None


def cf_crs(da: xr.DataArray) -> CRS | None:
    """Return the CRS of the CF grid mapping of `da`, or `None` if it has none.

    The grid mapping is the coordinate that `grid_mapping` names, in the encoding
    or the attrs of `da`. With no `grid_mapping`, it is a coordinate named
    `spatial_ref`, which rioxarray writes. `pyproj.CRS.from_cf` reads its attrs.
    """
    name = da.encoding.get("grid_mapping", da.attrs.get("grid_mapping"))
    if name is None:
        if "spatial_ref" not in da.coords:
            return None
        name = "spatial_ref"
    elif name not in da.coords:
        raise ValueError(
            f"The DataArray names the grid mapping {name!r}, which is not one of its coordinates. Open the data with decode_coords='all', which makes the grid mapping a coordinate, or pass crs=.",
        )

    try:
        return CRS.from_cf(dict(da.coords[name].attrs))
    except CRSError as error:
        raise ValueError(
            f"The grid mapping {name!r} of the DataArray gives no CRS: {error}. Pass crs=.",
        ) from error


def grid_mapping_coords(ds: xr.Dataset) -> xr.Dataset:
    """Return `ds` with each grid mapping that one of its data variables names as a coordinate.

    xarray decodes a CF grid mapping as a coordinate only with `decode_coords="all"`.
    By default it keeps the grid mapping as a data variable, which the attribute
    `grid_mapping` of an array names. As a coordinate, it is a coordinate of each
    array, where `cf_crs` reads it.
    """
    names = {
        da.encoding.get("grid_mapping", da.attrs.get("grid_mapping"))
        for da in ds.data_vars.values()
    }
    return ds.set_coords([name for name in ds.data_vars if name in names])


_LON_NAMES = {"lon", "longitude"}
_LAT_NAMES = {"lat", "latitude"}


def _is_axis(da: xr.DataArray, dim: Hashable, names: set[str], units: str) -> bool:
    if str(dim).lower() in names:
        return True
    coord = da.coords.get(dim)
    return coord is not None and coord.attrs.get("units") == units


def geographic_crs(da: xr.DataArray) -> CRS | None:
    """Return EPSG:4326 when the spatial dims look like longitude and latitude."""
    y_dim, x_dim = da.dims[-2], da.dims[-1]
    if _is_axis(da, x_dim, _LON_NAMES, "degrees_east") and _is_axis(
        da,
        y_dim,
        _LAT_NAMES,
        "degrees_north",
    ):
        return CRS.from_epsg(4326)
    return None


CRS_FINDERS: list[Callable[[xr.DataArray], CRS | None]] = [
    geozarr_crs,
    cf_crs,
]
"""Ways to find the CRS that the metadata of a DataArray states. Each metadata model is one function."""


def find_crs(da: xr.DataArray) -> CRS:
    """Return the CRS that the metadata of `da` states, else one from the names of its dims.

    Each finder in `CRS_FINDERS` reads one model of metadata, and two finders that
    state a CRS must state the same CRS. With no CRS in the metadata, spatial dims
    named like longitude and latitude give `EPSG:4326`.
    """
    stated = []
    for finder in CRS_FINDERS:
        crs = finder(da)
        if crs is not None:
            stated.append(crs)

    for other in stated[1:]:
        if not other.equals(stated[0], ignore_axis_order=True):
            raise ValueError(
                f"The metadata of the DataArray states two CRSs, {stated[0].name!r} and {other.name!r}. Pass crs= to choose one.",
            )

    if stated:
        return stated[0]

    geographic = geographic_crs(da)
    if geographic is None:
        raise ValueError(
            "Could not find a CRS: no GeoZarr proj:* attrs, no CF grid mapping, and "
            "the spatial dims are not named like longitude/latitude. Pass crs= (for "
            "example crs='EPSG:4326').",
        )

    return geographic


def dataset_crs(ds: xr.Dataset) -> CRS:
    """Return the CRS of `ds`, a Dataset of the variables of a source.

    The GeoZarr attrs of `ds` give the CRS of each variable. Else `find_crs` gives
    the CRS of each variable, and the variables have one CRS.
    """
    crs = geozarr_crs(ds)
    if crs is not None:
        return crs

    (first, first_da), *others = ds.data_vars.items()
    crs = find_crs(first_da)
    for name, da in others:
        other_crs = find_crs(da)
        if not other_crs.equals(crs, ignore_axis_order=True):
            raise ValueError(
                f"The variables {first!r} and {name!r} of the Dataset have two CRSs, {crs.name!r} and {other_crs.name!r}. Pass crs= to choose one.",
            )

    return crs


def roll_longitude(da: XarrayData, x_dim: Hashable) -> XarrayData:
    """Move a 0 to 360 longitude coordinate to -180 to 180, lazily.

    Left alone when there is no coordinate, or when rolling would split the
    grid (a region that straddles 180).
    """
    if x_dim not in da.coords:
        return da
    lon = da.coords[x_dim]
    if float(lon.max()) <= 180:
        return da

    rolled = da.assign_coords({x_dim: ((lon + 180) % 360) - 180}).sortby(x_dim)
    values = np.asarray(rolled.coords[x_dim].values)
    step = (float(values[-1]) - float(values[0])) / (len(values) - 1)
    if not _is_regular(values, step):
        return da
    return rolled


_MIN_TILE = 256
_MAX_TILE = 2048
_DEFAULT_TILE = 512


def _regular_chunk(da: xr.DataArray, dim: Hashable) -> int | None:
    """Return the chunk size on `dim` when chunks are regular, else `None`.

    Dask chunks win when present (they are what gets read); otherwise the
    store's chunks that xarray records on a lazily opened array.
    """
    if da.chunks is not None:
        sizes = da.chunksizes[dim]
        if len(set(sizes[:-1])) <= 1 and sizes[-1] <= sizes[0]:
            return int(sizes[0])
        return None

    preferred = da.encoding.get("preferred_chunks", {}).get(dim)
    return int(preferred) if preferred else None


def chunk_tile_size(
    da: xr.DataArray,
    y_dim: Hashable,
    x_dim: Hashable,
) -> tuple[int, int]:
    """Return `(tile_width, tile_height)` for `da`.

    A tile is a whole number of chunks, at least 256 px; without chunks, or
    past 2048 px, it is 512 px.
    """

    def from_chunk(dim: Hashable) -> int:
        chunk = _regular_chunk(da, dim)
        if chunk is None:
            return _DEFAULT_TILE
        tile = chunk * math.ceil(_MIN_TILE / chunk)
        return tile if tile <= _MAX_TILE else _DEFAULT_TILE

    return from_chunk(x_dim), from_chunk(y_dim)


def level_for(
    da: xr.DataArray,
    y_dim: Hashable,
    x_dim: Hashable,
    transform: Affine,
    tile: tuple[int, int],
) -> AffineLevel:
    """Return the `AffineLevel` describing `da` with the given grid and `(tile_width, tile_height)`."""
    return AffineLevel(
        transform=transform,
        width=int(da.sizes[x_dim]),
        height=int(da.sizes[y_dim]),
        tile_width=tile[0],
        tile_height=tile[1],
    )


def wgs84_bounds(level: AffineLevel, crs: CRS) -> Bbox:
    """Return the WGS84 bounding box of a level's array."""
    t = level.transform
    corners = [
        t * (0, 0),
        t * (level.width, 0),
        t * (0, level.height),
        t * (level.width, level.height),
    ]
    xs = [c[0] for c in corners]
    ys = [c[1] for c in corners]
    transformer = TransformerFromCRS(crs, "EPSG:4326", always_xy=True)
    return Bbox(*transformer.transform_bounds(min(xs), min(ys), max(xs), max(ys)))


# Web Mercator meters per CSS pixel at zoom 0 on the equator.
_ZOOM0_METERS_PER_PIXEL = 156543.03

# Below the default min_zoom a tile would be smaller than this fraction of its
# pixel size on screen, so a viewport would ask for too many tiles.
_MIN_TILE_SCREEN_FRACTION = 1 / 4


def default_min_zoom(level: AffineLevel, mpu: float, center_lat: float) -> int:
    """Return the viewport zoom below which the coarsest level is not requested.

    At that zoom one tile of `level` covers at least a quarter of its pixel
    size on screen, measured at `center_lat`.
    """
    t = level.transform
    pixel_meters = math.sqrt(abs(t.a * t.e)) * mpu
    screen_meters_per_pixel = _ZOOM0_METERS_PER_PIXEL * math.cos(
        math.radians(center_lat),
    )
    zoom = math.log2(screen_meters_per_pixel * _MIN_TILE_SCREEN_FRACTION / pixel_meters)
    return max(0, math.ceil(zoom))


@dataclass(frozen=True)
class MultiscaleLevel:
    """One level of a multiscale tree: the variables of its group, and where it is."""

    asset: str
    """The path of the group of the level, from the root of the tree."""

    dataset: xr.Dataset
    """The variables of the group that a source reads, and no other data variable."""

    transform: Affine
    """The affine transform from the edges of the pixels of `dataset` to the CRS."""


def multiscale_levels(tree: xr.DataTree) -> list[MultiscaleLevel]:
    """Return each level of a GeoZarr multiscale tree, in the order of its layout.

    The `multiscales` layout of the root names the group of each level, and the
    variables of a level are those that `dataset_variables` gives for the Dataset of
    its group. The transform of a level is the `spatial:transform` of its item of the
    layout, or comes from the coordinates of the level. Each level has the variables
    of the others, with the same dims and bands.
    """
    levels = []
    for item in _layout_items(tree):
        asset = _asset_of(item)
        dataset = _level_dataset(tree, asset)
        level = MultiscaleLevel(
            asset=asset,
            dataset=dataset,
            transform=_level_transform(tree, item, asset, dataset),
        )
        levels.append(level)

    first, *others = levels
    for level in others:
        if set(level.dataset.data_vars) != set(first.dataset.data_vars):
            raise ValueError(
                f"The level {level.asset!r} of the tree has the variables {_names(level.dataset)}, and the level {first.asset!r} has {_names(first.dataset)}. Each level of a multiscale tree has the variables of the others.",
            )

        for name, array in level.dataset.data_vars.items():
            first_array = first.dataset[name]
            same_bands = array.sizes.get(BAND_DIM) == first_array.sizes.get(BAND_DIM)
            if array.dims != first_array.dims or not same_bands:
                raise ValueError(
                    f"The variable {name!r} of the level {level.asset!r} of the tree has {_dims_and_bands(array)}, and of the level {first.asset!r} {_dims_and_bands(first_array)}. Each level of a multiscale tree has the dims and the bands of the others.",
                )

    return levels


def tree_crs(tree: xr.DataTree, level: MultiscaleLevel) -> CRS:
    """Return the CRS of a multiscale tree, from its GeoZarr attrs or from a level.

    The `proj:*` attrs of the root are the CRS of each level. Else `dataset_crs`
    reads the group of `level`: its own `proj:*` attrs, or its variables.
    """
    crs = geozarr_crs(tree)
    if crs is not None:
        return crs

    return dataset_crs(level.dataset)


def _layout_items(tree: xr.DataTree) -> list[Mapping[str, Any]]:
    """Return the items of the `multiscales` layout of the root of `tree`, one for each level."""
    multiscales = tree.attrs.get("multiscales")
    items = multiscales.get("layout") if isinstance(multiscales, dict) else None
    if (
        not isinstance(items, list)
        or not items
        or not all(isinstance(item, dict) for item in items)
    ):
        raise ValueError(
            "XarraySource.from_datatree takes a multiscale tree: the attributes of its root have 'multiscales', with a 'layout' of one item for each level, as in https://github.com/zarr-conventions/multiscales.",
        )

    return items


def _asset_of(item: Mapping[str, Any]) -> str:
    """Return the `asset` of an item of the layout: the path of a group, from the root."""
    asset = item.get("asset")
    if not isinstance(asset, str) or not asset or asset.startswith("/"):
        raise ValueError(
            f"An item of the multiscales layout has the asset {asset!r}, and an asset is the path of a group from the root of the tree, such as '0'.",
        )

    return asset


def _level_dataset(tree: xr.DataTree, asset: str) -> xr.Dataset:
    """Return the variables of a source of the group that `asset` names, as a Dataset."""
    import xarray as xr

    try:
        node = tree[asset]
    except KeyError:
        raise ValueError(
            f"The multiscales layout names the level {asset!r}, which the tree does not have.",
        ) from None

    # An array in the place of a group is a value of the layout, so its error is a
    # `ValueError`, as each other error of the layout is.
    if not isinstance(node, xr.DataTree):
        raise ValueError(  # noqa: TRY004
            f"The level {asset!r} of the multiscales layout is an array, and each level of a tree is a group that holds its arrays as data variables.",
        )

    dataset = grid_mapping_coords(node.to_dataset())
    variables = dataset_variables(dataset, where=f"the level {asset!r} of the tree")
    return dataset[list(variables)]


def _level_transform(
    tree: xr.DataTree,
    item: Mapping[str, Any],
    asset: str,
    dataset: xr.Dataset,
) -> Affine:
    """Return the transform of a level: its `spatial:transform`, else from its coordinates."""
    from affine import Affine

    values = item.get("spatial:transform")
    if values is not None:
        # The spatial convention gives the six coefficients of an `Affine`, from the
        # edges of the pixels for its default registration, "pixel".
        if not (
            isinstance(values, list)
            and len(values) == 6
            and all(isinstance(value, (int, float)) for value in values)
        ):
            raise ValueError(
                f"The level {asset!r} of the tree has the spatial:transform {values!r}, and a spatial:transform is six numbers [a, b, c, d, e, f].",
            )

        registration = tree.attrs.get("spatial:registration", "pixel")
        if registration != "pixel":
            raise ValueError(
                f"The tree has the spatial:registration {registration!r}, and XarraySource reads the spatial:transform of the registration 'pixel'.",
            )

        return Affine(*values)

    y_dim, x_dim = spatial_dims(next(iter(dataset.data_vars.values())))
    try:
        return coordinate_transform(dataset, y_dim, x_dim)
    except ValueError as error:
        raise ValueError(
            f"The level {asset!r} of the tree has no spatial:transform in the multiscales layout, and its coordinates give no grid. Give its item of the layout a spatial:transform.",
        ) from error


def _names(dataset: xr.Dataset) -> str:
    """Return the names of the variables of `dataset`, as an error names them."""
    return ", ".join(map(repr, dataset.data_vars))


def _dims_and_bands(array: xr.DataArray) -> str:
    """Return the dims of `array` and its count of bands, as an error names them."""
    text = f"the dims {array.dims}"
    if BAND_DIM in array.sizes:
        text += f" with {array.sizes[BAND_DIM]} bands"

    return text


class WindowLoader:
    """Load tile windows without blocking the event loop.

    Starts with `load_async` when `use_async` is set, and switches to a thread
    for good the first time the backend raises `NotImplementedError`.
    """

    def __init__(self, *, use_async: bool) -> None:
        self.use_async = use_async

    async def load(self, window: xr.Dataset) -> xr.Dataset:
        """Return `window` with its data in memory."""
        if self.use_async:
            try:
                return await window.load_async()
            except NotImplementedError:
                self.use_async = False

        return await asyncio.to_thread(window.load)

from __future__ import annotations

import itertools
import math
from typing import TYPE_CHECKING, Any, Literal, get_args

import numpy as np
from pyproj import CRS

from lonboard.raster._models import AffineTileset
from lonboard.raster._source._base import (
    RasterSource,
    StorageType,
    TileArray,
    TileArrays,
    _require_raster_expr,
    _storage_type_of,
)
from lonboard.raster._source._xarray_grid import (
    BAND_DIM,
    WindowLoader,
    chunk_tile_size,
    coordinate_transform,
    default_min_zoom,
    find_crs,
    level_for,
    multiscale_levels,
    roll_longitude,
    spatial_dims,
    tree_crs,
    wgs84_bounds,
)
from lonboard.traits._raster import meters_per_unit

if TYPE_CHECKING:
    from collections.abc import Hashable, Mapping

    import xarray as xr
    from affine import Affine
    from raster_expr import Expr, TileAxis
    from raster_expr.client import Input

    from lonboard.raster._source._xarray_grid import MultiscaleLevel


_SOURCE_NUMBERS = itertools.count()
"""The number of each new source, which makes the name of its input."""

_FILL_VALUE_ATTRIBUTES = ("_FillValue", "missing_value")
"""The CF attributes whose values mark a pixel that is not valid."""


class XarraySource(RasterSource["xr.DataArray"]):
    """An xarray [DataArray][xarray.DataArray] or multiscale [DataTree][xarray.DataTree], as a source of a [RasterLayer][lonboard.RasterLayer].

    The array has the dims `(y, x)`, or `(band, y, x)` for an array of bands, with
    the dim of the bands named `band`. Python reads the window of each tile that the
    browser asks for, so the array can be in memory, in dask, or opened lazily from
    a store such as Zarr.

    The grid of the array comes from the 1-D coordinates of its spatial dims, which
    are the centers of the pixels, or from `transform`. Its CRS comes from `crs`, or
    from the metadata of the array: the GeoZarr attributes `proj:code`, `proj:wkt2`
    or `proj:projjson`, or a CF grid mapping, such as the coordinate `spatial_ref`
    that rioxarray writes. xarray keeps the grid mapping of a netCDF or Zarr file as
    a coordinate of the array only with `decode_coords="all"`. With no CRS in the
    metadata, the CRS is `EPSG:4326` for spatial dims named like longitude and
    latitude. A longitude of 0 to 360 is moved to -180 to 180. A tile is a whole
    number of chunks of the array, of at least 256 pixels, and 512 pixels for an
    array with no chunks.

    A GeoZarr multiscale tree is a source too, with
    [from_datatree][lonboard.raster.XarraySource.from_datatree]: the source has one
    level for each level of the tree. The map reads the coarse levels when it is
    zoomed out, and the fine levels when it is zoomed in.

    A layer of the source has a default `min_zoom`, below which the map asks for no
    tile: at that zoom one tile of the array covers a quarter of its size on the
    screen. For a tree, this is a tile of its coarsest level. Give `min_zoom` to the
    layer to draw at a smaller zoom.

    For an expression, the array of the source has the data type of the DataArray:
    `int8`, `int16`, `int32`, `uint8`, `uint16`, `uint32` or `float32`, and
    `float64` read as `float32`. Give `dtype` for a data type that the browser does
    not read, such as `int64`. A pixel that is not finite is not valid, such as the
    NaN that xarray gives for a fill value when it decodes the data. For data that
    xarray did not decode, the value of the attribute `_FillValue` or
    `missing_value` is the nodata value of the array. The source does not read
    `valid_min`, `valid_max` or `valid_range`, as xarray does not.

    A callback gets each tile as a `DataArray`: the window of the array, with its
    coordinates, in the data type of the array.

    !!! warning
        Expressions are experimental. This API can change in a later version.

    **Example:**

    Draw the air temperature of the xarray tutorial in gray, with an expression:

    ```py
    import raster_expr as rx
    import xarray as xr

    from lonboard import Map, RasterLayer
    from lonboard.raster import XarraySource

    air = xr.tutorial.open_dataset("air_temperature")["air"].isel(time=0)
    source = XarraySource(air)
    kelvin = source.to_expr()
    gray = rx.clip((kelvin - 230.0) / 80.0 * 255.0, 0.0, 255.0).astype("uint32")
    layer = RasterLayer(source, render=rx.rgb(gray, gray, gray))
    m = Map(layer)
    ```

    Draw it with a colormap of matplotlib, in a callback that renders each tile in
    Python:

    ```py
    import io

    from matplotlib import colormaps
    from PIL import Image

    from lonboard.raster import EncodedImage

    def render(tile: xr.DataArray) -> EncodedImage:
        rgba = colormaps["viridis"]((tile.values - 230.0) / 80.0, bytes=True)
        buffer = io.BytesIO()
        Image.fromarray(rgba).save(buffer, format="PNG")
        return EncodedImage(data=buffer.getvalue(), media_type="image/png")

    layer = RasterLayer(XarraySource(air), render=render)
    ```
    """

    def __init__(
        self,
        data: xr.DataArray,
        /,
        *,
        crs: CRS | str | int | None = None,
        transform: Affine | None = None,
        dtype: StorageType | None = None,
    ) -> None:
        """Make a source of a DataArray.

        Args:
            data: A `DataArray` with the dims `(y, x)` or `(band, y, x)`. Select
                each other dim first, such as with `.isel(time=0)`.

        Keyword Args:
            crs: The coordinate reference system of the array, as anything that
                [pyproj.CRS.from_user_input][pyproj.crs.CRS.from_user_input] takes.
                By default, the source reads it from the array.
            transform: The [`affine.Affine`](https://github.com/rasterio/affine)
                from the edges of the pixels to `crs`. By default, the source
                computes it from the coordinates of the spatial dims, which must be
                evenly spaced.
            dtype: The data type of the tiles of an expression, such as `"float32"`
                or `"int32"` for an array of `int64`. Each tile is cast to it after
                its window is read, so the source reads no more of the array.
                `"float32"` rounds each value to its nearest `float32`. An integer
                type refuses a tile with a value that the type does not hold, with
                an error on the map. The nodata value of the array gets the same
                cast. A callback gets the tiles as they are.

        Raises:
            TypeError: If `data` is not a `DataArray`.
            ValueError: If the dims of `data` are not `(y, x)` or `(band, y, x)`,
                if the source finds no CRS or no regular grid, or if `dtype` is not
                a data type of an expression or casts a float to an integer. Also
                if the metadata of `data` states two CRSs, or names a grid mapping
                that is not a coordinate of `data` or that gives no CRS.
            ImportError: If xarray or affine is not installed.

        """
        _require_xarray()
        import xarray as xr

        if not isinstance(data, xr.DataArray):
            raise _not_a_data_array_err(data, xr)

        y_dim, x_dim = spatial_dims(data)
        crs = CRS.from_user_input(crs) if crs is not None else find_crs(data)

        # A transform places the array, and its coordinates are not read.
        if transform is None:
            if crs.is_geographic:
                data = roll_longitude(data, x_dim)
            transform = coordinate_transform(data, y_dim, x_dim)

        self._init_levels([data], [transform], crs=crs, dtype=dtype)

    @classmethod
    def from_datatree(
        cls,
        tree: xr.DataTree,
        /,
        *,
        variable: str,
        crs: CRS | str | int | None = None,
        dtype: StorageType | None = None,
    ) -> XarraySource:
        """Make a source of a GeoZarr multiscale tree, with one level for each level of the tree.

        The root of the tree has the attribute `multiscales` of the
        [multiscales convention](https://github.com/zarr-conventions/multiscales),
        whose `layout` names the group of each level. The group of a level holds its
        array as the data variable `variable`, with the dims `(y, x)` or
        `(band, y, x)`. The levels have the same dims, data type and fill values.

        The grid of a level comes from the `spatial:transform` of its item of the
        layout, or from the coordinates of its array, as for a `DataArray`. A tile is
        a whole number of chunks of its level. Unlike for a `DataArray`, the source
        does not move a longitude of 0 to 360 to -180 to 180.

        **Example:**

        Draw the elevation of a 10 m DEM of the United States, in gray:

        ```py
        import raster_expr as rx
        import xarray as xr
        from obstore.store import HTTPStore
        from zarr.storage import ObjectStore

        from lonboard import Map, RasterLayer
        from lonboard.raster import XarraySource

        url = "https://carbonplan-share.s3.us-west-2.amazonaws.com/zarr-layer-examples/USGS-CONUS-DEM-10m.zarr"
        store = ObjectStore(HTTPStore.from_url(url), read_only=True)
        tree = xr.open_datatree(store, engine="zarr", chunks=None)
        source = XarraySource.from_datatree(tree, variable="DEM")
        elevation = source.to_expr()
        gray = rx.clip(elevation / 4000.0 * 255.0, 0.0, 255.0).astype("uint32")
        layer = RasterLayer(source, render=rx.rgb(gray, gray, gray))
        m = Map(layer)
        ```

        Args:
            tree: A `DataTree` of a multiscale group, such as from
                [xarray.open_datatree][] with `engine="zarr"`.

        Keyword Args:
            variable: The name of the data variable to draw, in the group of each
                level.
            crs: The coordinate reference system of the levels, as anything that
                [pyproj.CRS.from_user_input][pyproj.crs.CRS.from_user_input] takes.
                By default, the source reads it from the GeoZarr attributes
                `proj:code`, `proj:wkt2` or `proj:projjson` of the root of the tree
                or of the group of a level, or from the array of a level, as for a
                `DataArray`.
            dtype: The data type of the tiles of an expression, as for a
                `DataArray`.

        Returns:
            The source.

        Raises:
            TypeError: If `tree` is not a `DataTree`.
            ValueError: If the root of `tree` has no `multiscales` layout, if the
                layout names a level that is not a group of the tree, or if the
                group of a level has no data variable `variable`. If two levels
                differ in their dims, data type or fill values, or have one pixel
                size. If the `spatial:transform` of a level is not six numbers of
                the registration `"pixel"`, or if a level has neither a
                `spatial:transform` nor a regular grid. If the source finds no CRS,
                or if the metadata of a level states two CRSs or names a grid
                mapping that it does not have, or if `dtype` is not a data type of
                an expression or casts a float to an integer.
            ImportError: If xarray or affine is not installed.

        """
        _require_xarray()
        import xarray as xr

        if not isinstance(tree, xr.DataTree):
            raise _not_a_data_tree_err(tree, xr)

        levels = multiscale_levels(tree, variable)
        _check_one_input(levels)
        crs = CRS.from_user_input(crs) if crs is not None else tree_crs(tree, levels[0])

        # `__init__` takes a DataArray. So this method makes the instance with
        # `__new__`, and then sets its levels.
        source = cls.__new__(cls)
        source._init_levels(  # noqa: SLF001
            [level.array for level in levels],
            [level.transform for level in levels],
            crs=crs,
            dtype=dtype,
        )

        return source

    def _init_levels(
        self,
        arrays: list[xr.DataArray],
        transforms: list[Affine],
        *,
        crs: CRS,
        dtype: StorageType | None,
    ) -> None:
        """Set the levels of the source: an array and its transform for each level.

        The arrays can be in any order, and they have the same dims and data type.
        """
        first = arrays[0]
        y_dim, x_dim = spatial_dims(first)
        self._dtype: StorageType | None = (
            None if dtype is None else _cast_type(first.dtype, dtype)
        )

        levels = [
            level_for(
                array,
                y_dim,
                x_dim,
                transform,
                chunk_tile_size(array, y_dim, x_dim),
            )
            for array, transform in zip(arrays, transforms, strict=True)
        ]
        self._tileset = AffineTileset(levels, crs=crs)

        # The `z` of a tile is the index of its level in the tileset, which has the
        # coarsest level first. So the arrays have the order of its levels.
        self._arrays = [arrays[levels.index(level)] for level in self._tileset.levels]
        self._y_dim = y_dim
        self._x_dim = x_dim
        self._band_count = first.sizes[BAND_DIM] if first.ndim == 3 else None

        # `load_async` would compute a level of dask on the event loop.
        self._loader = WindowLoader(
            use_async=all(array.chunks is None for array in arrays),
        )
        self._name = f"xarray-{next(_SOURCE_NUMBERS)}"

        coarsest = self._tileset.levels[0]
        self._bounds = wgs84_bounds(coarsest, crs)
        self._center = (
            (self._bounds.minx + self._bounds.maxx) / 2,
            (self._bounds.miny + self._bounds.maxy) / 2,
        )
        mpu = meters_per_unit(crs)
        self._min_zoom = default_min_zoom(coarsest, mpu, self._center[1])

    def to_expr(self) -> Expr:
        """Return the array of this source as a raster-expr expression: the whole array of a tile.

        For an array of `(band, y, x)`, the expression has each band. To get one
        band, index or unpack the source: `source[0]` is the first band, and
        `red, green, blue = source` gives the bands of an array of three.

        Returns:
            The expression, of [raster-expr](https://pypi.org/project/raster-expr/).

        Raises:
            ImportError: If raster-expr is not installed.
            ValueError: If the browser does not read the data type of the array and
                the source has no `dtype`, or if the attributes `_FillValue` and
                `missing_value` of the array give two values.
            OverflowError: If the fill value of the array does not fit the data type
                of the input, such as `-9999` for `uint8`.

        """
        _require_raster_expr()
        import raster_expr as rx

        storage_type = self._storage_type()
        dims: list[tuple[str, TileAxis | int]] = [("y", rx.Y), ("x", rx.X)]
        if self._band_count is not None:
            dims = [("band", self._band_count), *dims]

        return rx.input(
            self._name,
            dtype=storage_type,
            nodata=self._nodata(storage_type),
            dims=dims,
        )

    def _inputs(self) -> dict[str, Input]:
        from raster_expr.client import Program

        # A program gives each array that it reads as an `Input`. A plane of the
        # input of this source is a program of its own: the whole input of an
        # array of `(y, x)`, and one band of an array of `(band, y, x)`.
        expr = self.to_expr()
        plane = expr if self._band_count is None else expr[0]
        return Program(plane.astype("float32")).inputs

    async def _fetch_tile(self, x: int, y: int, z: int) -> xr.DataArray:
        level = self._tileset.levels[z]
        rows = slice(y * level.tile_height, (y + 1) * level.tile_height)
        columns = slice(x * level.tile_width, (x + 1) * level.tile_width)
        window = self._arrays[z].isel({self._y_dim: rows, self._x_dim: columns})
        return await self._loader.load(window)

    def _tile_arrays(self, tile: xr.DataArray) -> TileArrays:
        storage_type = self._storage_type()
        values = tile.values
        _check_range(values, storage_type)

        # The dims of a tile are those of the input, in the same order. The cast
        # of a tile, such as of `float64` to `float32`, or of big-endian data to
        # the byte order of the machine, is a copy.
        data = np.ascontiguousarray(values, dtype=storage_type)
        axes: tuple[int | Literal["y", "x"], ...] = ("y", "x")
        if self._band_count is not None:
            axes = (self._band_count, "y", "x")
        array = TileArray(name=self._name, data=data, axes=axes)
        return TileArrays(
            width=tile.sizes[self._x_dim],
            height=tile.sizes[self._y_dim],
            arrays=(array,),
            masks=(),
        )

    def _storage_type(self) -> StorageType:
        """Return the data type of the tiles of an expression.

        Raises:
            ValueError: If the browser does not read the data type of the array, and
                the source has no `dtype`.

        """
        if self._dtype is not None:
            return self._dtype

        dtype = self._arrays[0].dtype
        storage_type = _storage_type_of(dtype.newbyteorder("="))
        if storage_type is None:
            raise _no_storage_type_err(dtype)

        return storage_type

    def _nodata(self, storage_type: StorageType) -> float | None:
        """Return the nodata value of the input: the fill value of the array, cast.

        Raises:
            ValueError: If the attributes `_FillValue` and `missing_value` give two
                values.

        """
        values = _fill_values(self._arrays[0].attrs)
        if len(values) > 1:
            raise ValueError(
                f"The DataArray has the fill values {', '.join(map(repr, values))} in its attributes _FillValue and missing_value, and an expression reads one nodata value. Open the data with the decoding of xarray (mask_and_scale=True, its default), which makes each fill value NaN, or keep one of the attributes.",
            )

        if not values:
            return None

        # The nodata value gets the cast of the pixels, so that a pixel with the
        # nodata value still equals it. A value that `float32` cannot hold becomes
        # an infinity for both.
        [value] = values
        if storage_type == "float32":
            with np.errstate(over="ignore"):
                return float(np.float32(value))

        return value


def _require_xarray() -> None:
    """Raise an `ImportError` that says how to install xarray and affine, if one is missing."""
    try:
        import affine  # noqa: F401
        import xarray  # noqa: F401
    except ImportError as error:
        raise ImportError(
            "XarraySource needs the packages xarray and affine.\n"
            "Run `pip install 'lonboard[xarray]'`.",
        ) from error


def _not_a_data_array_err(data: object, xr: Any) -> TypeError:
    """Return the error of a value that is not a `DataArray`."""
    message = f"XarraySource takes an xarray DataArray, and not {type(data).__name__!r}"
    if isinstance(data, xr.Dataset):
        message += ". Select one variable of the Dataset first, such as ds['name']"
    elif isinstance(data, xr.DataTree):
        message += ". Make the source of a multiscale tree with XarraySource.from_datatree(tree, variable='name')"

    return TypeError(message)


def _not_a_data_tree_err(tree: object, xr: Any) -> TypeError:
    """Return the error of a value that is not a `DataTree`."""
    message = f"XarraySource.from_datatree takes an xarray DataTree, and not {type(tree).__name__!r}"
    if isinstance(tree, xr.DataArray):
        message += ". Make the source of a DataArray with XarraySource(data)"

    return TypeError(message)


def _check_one_input(levels: list[MultiscaleLevel]) -> None:
    """Raise a `ValueError` if two levels of a tree differ in their data type or fill values.

    An expression reads each level of a tree as one input, which has one data type and
    one nodata value.
    """
    first, *others = levels
    for level in others:
        if level.array.dtype != first.array.dtype:
            raise ValueError(
                f"The level {level.asset!r} of the tree has the data type {level.array.dtype}, and the level {first.asset!r} has {first.array.dtype}. Each level of a multiscale tree has one data type.",
            )

        fill_values = _fill_values(level.array.attrs)
        if fill_values != _fill_values(first.array.attrs):
            raise ValueError(
                f"The level {level.asset!r} of the tree has the fill values {fill_values}, and the level {first.asset!r} has {_fill_values(first.array.attrs)}. Each level of a multiscale tree has the same fill values.",
            )


def _cast_type(dtype: np.dtype, cast: Any) -> StorageType:
    """Parse the `dtype` of a source: a data type of an expression, which `dtype` casts to.

    Raises:
        ValueError: If `cast` is not a data type of an expression, or if numpy does
            not cast `dtype` to it with the casting `same_kind`, such as a float to
            an integer.

    """
    for storage_type in get_args(StorageType):
        if cast != storage_type:
            continue

        if not np.can_cast(dtype, storage_type, casting="same_kind"):
            raise ValueError(
                f"XarraySource does not cast the data type {dtype} of the DataArray to {storage_type}. Cast the values of a tile in the expression, such as with .astype(...), or draw it with a render callback.",
            )

        return storage_type

    raise ValueError(
        f"dtype must be a data type of an expression: {', '.join(get_args(StorageType))}, and not {cast!r}",
    )


def _no_storage_type_err(dtype: np.dtype) -> ValueError:
    """Return the error of an array whose data type the browser does not read."""
    message = f"The DataArray has the data type {dtype}, which the browser does not read for an expression."
    if any(np.can_cast(dtype, t, casting="same_kind") for t in get_args(StorageType)):
        message += " Give XarraySource the data type of its tiles, such as dtype='float32', or dtype='int32' for values that int32 holds."
    else:
        message += " Draw it with a render callback."

    return ValueError(message)


def _check_range(values: np.ndarray, storage_type: StorageType) -> None:
    """Raise a `ValueError` if a cast to an integer type changes a value of `values`.

    Numpy wraps a value that the type does not hold. A cast that is safe holds each
    value, and a float holds each integer, rounded.
    """
    if not np.issubdtype(storage_type, np.integer) or np.can_cast(
        values.dtype,
        storage_type,
        casting="safe",
    ):
        return

    limits = np.iinfo(storage_type)
    if values.size > 0 and (values.min() < limits.min or values.max() > limits.max):
        raise ValueError(
            f"The tile has values from {values.min()} to {values.max()}, and {storage_type} holds values from {limits.min} to {limits.max}. Give XarraySource dtype='float32'.",
        )


def _fill_values(attrs: Mapping[Hashable, Any]) -> list[Any]:
    """Return each value of the attributes `_FillValue` and `missing_value`, but NaN.

    A NaN pixel is not valid already, as each pixel that is not finite is.
    """
    values = []
    for name in _FILL_VALUE_ATTRIBUTES:
        for value in np.ravel(attrs.get(name, [])).tolist():
            is_nan = isinstance(value, float) and math.isnan(value)
            if not is_nan and value not in values:
                values.append(value)

    return values

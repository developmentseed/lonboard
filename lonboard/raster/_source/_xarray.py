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
    _no_array_err,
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
    roll_longitude,
    spatial_dims,
    wgs84_bounds,
)
from lonboard.traits._raster import meters_per_unit

if TYPE_CHECKING:
    from collections.abc import Hashable, Mapping, Sequence

    import xarray as xr
    from affine import Affine
    from raster_expr import Expr, TileAxis
    from raster_expr.client import Input


_SOURCE_NUMBERS = itertools.count()
"""The number of each new source, which makes the name of its input."""

_MISSING_VALUE_ATTRIBUTES = ("_FillValue", "missing_value")
"""The CF attributes whose values mark a pixel that is not valid."""


class XarraySource(RasterSource["xr.DataArray"]):
    """An xarray [DataArray][xarray.DataArray], as a source of a [RasterLayer][lonboard.RasterLayer].

    The array has the dims `(y, x)`, or `(band, y, x)` for an array of bands, with
    the dim of the bands named `band`. Python reads the window of each tile that the
    browser asks for, so the array can be in memory, in dask, or opened lazily from
    a store such as Zarr.

    The grid of the array comes from the 1-D coordinates of its spatial dims, which
    are the centers of the pixels, or from `transform`. Its CRS comes from `crs`, or
    from the GeoZarr attributes `proj:code`, `proj:wkt2` or `proj:projjson`, or is
    `EPSG:4326` for spatial dims named like longitude and latitude. A longitude of 0
    to 360 is moved to -180 to 180. A tile is a whole number of chunks of the array,
    of at least 256 pixels, and 512 pixels for an array with no chunks.

    A layer of the source has a default `min_zoom`, below which the map asks for no
    tile: at that zoom one tile of the array covers a quarter of its size on the
    screen. Give `min_zoom` to the layer to draw at a smaller zoom.

    For an expression, the array of the source has the data type of the DataArray:
    `int8`, `int16`, `int32`, `uint8`, `uint16`, `uint32` or `float32`, and
    `float64` read as `float32`. Give `dtype` for a data type that the browser does
    not read, such as `int64`. A pixel that is not finite is not valid, such as the
    NaN that xarray gives for a missing value when it decodes the data. For data that
    xarray did not decode, the value of the CF attribute `_FillValue` or
    `missing_value`, which marks missing data, is the nodata value of the array. The
    source does not read `valid_min`, `valid_max` or `valid_range`, as xarray does
    not.

    The `fill_value` of a Zarr array is not a nodata value: it is the value of an
    element that is not stored, and the source does not read it. For a Zarr v2
    store, xarray gives that `fill_value` as `_FillValue`, unless the store is opened
    with `use_zarr_fill_value_as_mask=False`.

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
                a data type of an expression or casts a float to an integer.
            ImportError: If xarray or affine is not installed.

        """
        _require_xarray()
        import xarray as xr

        if not isinstance(data, xr.DataArray):
            raise _not_a_data_array_err(data, xr)

        y_dim, x_dim = spatial_dims(data)
        crs = CRS.from_user_input(crs) if crs is not None else find_crs(data)
        self._dtype: StorageType | None = (
            None if dtype is None else _cast_type(data.dtype, dtype)
        )

        # A transform places the array, and its coordinates are not read.
        if transform is None:
            if crs.is_geographic:
                data = roll_longitude(data, x_dim)
            transform = coordinate_transform(data, y_dim, x_dim)

        # One level, yet: a multiscale tree gives one array for each level.
        tile = chunk_tile_size(data, y_dim, x_dim)
        arrays = [data]
        levels = [level_for(data, y_dim, x_dim, transform, tile)]
        self._tileset = AffineTileset(levels, crs=crs)

        # The `z` of a tile is the index of its level in the tileset, which has the
        # coarsest level first. So the arrays have the order of its levels.
        self._arrays = [arrays[levels.index(level)] for level in self._tileset.levels]
        self._y_dim = y_dim
        self._x_dim = x_dim
        self._band_count = data.sizes[BAND_DIM] if data.ndim == 3 else None
        self._loader = WindowLoader(use_async=data.chunks is None)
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
        """Return this DataArray as a raster-expr expression: the whole array of a tile.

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
            OverflowError: If the value of `_FillValue` or `missing_value` does not
                fit the data type of the input, such as `-9999` for `uint8`.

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

    def _input(self, name: str) -> Input | None:
        from raster_expr.client import Program

        if name != self._name:
            return None

        # A program gives each array that it reads as an `Input`. A plane of the
        # input of this source is a program of its own: the whole input of an
        # array of `(y, x)`, and one band of an array of `(band, y, x)`.
        expr = self.to_expr()
        plane = expr if self._band_count is None else expr[0]
        return Program(plane.astype("float32")).inputs[name]

    async def _fetch_tile(self, x: int, y: int, z: int) -> xr.DataArray:
        level = self._tileset.levels[z]
        rows = slice(y * level.tile_height, (y + 1) * level.tile_height)
        columns = slice(x * level.tile_width, (x + 1) * level.tile_width)
        window = self._arrays[z].isel({self._y_dim: rows, self._x_dim: columns})
        return await self._loader.load(window)

    async def _fetch_arrays(
        self,
        x: int,
        y: int,
        z: int,
        names: Sequence[str],
    ) -> TileArrays:
        # The source gives one array, so a shader that reads an array of the source
        # reads that one.
        for name in names:
            if name != self._name:
                raise _no_array_err(name)

        return self._tile_arrays(await self._fetch_tile(x, y, z))

    def _tile_arrays(self, tile: xr.DataArray) -> TileArrays:
        """Return the array of a tile, in the order of the bytes of the input."""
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
        """Return the nodata value of the input: the CF missing value of the array, cast.

        Raises:
            ValueError: If the attributes `_FillValue` and `missing_value` give two
                values.

        """
        values = _missing_values(self._arrays[0].attrs)
        if len(values) > 1:
            raise ValueError(
                f"The DataArray has the values {', '.join(map(repr, values))} in its attributes _FillValue and missing_value, and an expression reads one nodata value. Open the data with the decoding of xarray (mask_and_scale=True, its default), which makes each fill value NaN, or keep one of the attributes.",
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

    return TypeError(message)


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


def _missing_values(attrs: Mapping[Hashable, Any]) -> list[Any]:
    """Return each value of the CF attributes `_FillValue` and `missing_value`, but NaN.

    A NaN pixel is not valid already, as each pixel that is not finite is.
    """
    values = []
    for name in _MISSING_VALUE_ATTRIBUTES:
        for value in np.ravel(attrs.get(name, [])).tolist():
            is_nan = isinstance(value, float) and math.isnan(value)
            if not is_nan and value not in values:
                values.append(value)

    return values

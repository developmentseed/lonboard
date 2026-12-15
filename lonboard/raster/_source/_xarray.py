from __future__ import annotations

import itertools
import math
from dataclasses import dataclass
from typing import (
    TYPE_CHECKING,
    Any,
    Literal,
    SupportsIndex,
    TypeVar,
    cast,
    get_args,
    overload,
)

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
    dataset_crs,
    dataset_variables,
    default_min_zoom,
    grid_mapping_coords,
    level_for,
    multiscale_levels,
    roll_longitude,
    spatial_dims,
    tree_crs,
    wgs84_bounds,
)
from lonboard.traits._raster import meters_per_unit

if TYPE_CHECKING:
    from collections.abc import Hashable, Mapping, Sequence

    import xarray as xr
    from affine import Affine
    from numpy.typing import NDArray
    from raster_expr import Expr, TileAxis
    from raster_expr.client import Input

    from lonboard.raster._source._xarray_grid import MultiscaleLevel


_SOURCE_NUMBERS = itertools.count()
"""The number of each new source, which makes the names of its inputs."""

_MISSING_VALUE_ATTRIBUTES = ("_FillValue", "missing_value")
"""The CF attributes whose values mark a pixel that is not valid."""

_ARRAY = "__lonboard_array__"
"""The name of the array of a source of a DataArray in the Dataset of each level."""

TileT = TypeVar("TileT", "xr.DataArray", "xr.Dataset")
"""The tile of a callback: the window of a DataArray, or of a Dataset."""


@dataclass(frozen=True)
class _Array:
    """One array of a source, which an expression reads as one input."""

    key: Hashable
    """The name of the array in the Dataset of each level."""

    input_name: str
    """The name of the input of raster-expr that reads the array."""

    subject: str
    """The array as an error names it, such as "The variable 'air'"."""

    band_count: int | None
    """The count of the bands of an array of `(band, y, x)`, or `None` for `(y, x)`."""

    dtype: np.dtype
    """The data type of the array."""

    cast: StorageType | None
    """The `dtype` of the source for the array: the data type of its tiles, or `None`."""

    missing_values: list[Any]
    """Each value of the CF attributes `_FillValue` and `missing_value`, but NaN."""

    def to_expr(self) -> Expr:
        """Return the array as a raster-expr expression: the whole array of a tile."""
        _require_raster_expr()
        import raster_expr as rx

        storage_type = self.storage_type()
        dims: list[tuple[str, TileAxis | int]] = [("y", rx.Y), ("x", rx.X)]
        if self.band_count is not None:
            dims = [("band", self.band_count), *dims]

        return rx.input(
            self.input_name,
            dtype=storage_type,
            nodata=self.nodata(storage_type),
            dims=dims,
        )

    def storage_type(self) -> StorageType:
        """Return the data type of the tiles of an expression.

        Raises:
            ValueError: If the browser does not read the data type of the array, and
                the source has no `dtype`.

        """
        if self.cast is not None:
            return self.cast

        storage_type = _storage_type_of(self.dtype.newbyteorder("="))
        if storage_type is None:
            raise _no_storage_type_err(self.dtype, self.subject)

        return storage_type

    def nodata(self, storage_type: StorageType) -> float | None:
        """Return the nodata value of the input: the CF missing value of the array, cast.

        Raises:
            ValueError: If the attributes `_FillValue` and `missing_value` give two
                values.

        """
        values = self.missing_values
        if len(values) > 1:
            raise ValueError(
                f"{self.subject} has the values {', '.join(map(repr, values))} in its attributes _FillValue and missing_value, and an expression reads one nodata value. Open the data with the decoding of xarray (mask_and_scale=True, its default), which makes each missing value NaN, or keep one of the attributes.",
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

    def tile_array(self, values: NDArray[Any]) -> TileArray:
        """Return the values of the window of a tile as the array of the input."""
        storage_type = self.storage_type()
        _check_range(values, storage_type)

        # The dims of a tile are those of the input, in the same order. The cast
        # of a tile, such as of `float64` to `float32`, or of big-endian data to
        # the byte order of the machine, is a copy.
        data = np.ascontiguousarray(values, dtype=storage_type)
        axes: tuple[int | Literal["y", "x"], ...] = ("y", "x")
        if self.band_count is not None:
            axes = (self.band_count, "y", "x")

        return TileArray(name=self.input_name, data=data, axes=axes)


@dataclass(frozen=True)
class _OneArray:
    """The form of a source of a DataArray: one array, with no name of a variable."""

    array: _Array
    """The array."""

    name: Hashable
    """The name of the DataArray, which a tile of a callback keeps."""


@dataclass(frozen=True)
class _Variables:
    """The form of a source of a Dataset or of a tree: an array for each variable."""

    arrays: dict[str, _Array]
    """The array of each variable, by the name of the variable."""


class XarraySource(RasterSource[TileT]):
    """xarray data, as a source of a [RasterLayer][lonboard.RasterLayer]: a [Dataset][xarray.Dataset], a [DataArray][xarray.DataArray] or a multiscale [DataTree][xarray.DataTree].

    A source of a `Dataset` has an array for each data variable with the dims
    `(y, x)` or `(band, y, x)`, with the dim of the bands named `band`. Index the
    source with the name of a variable to get its array as an expression:
    `source["air"]`. Index that expression to get a band: `source["rgb"][0]`. The
    variables are on one grid. A data variable with fewer than two dims is not an
    array of the source, such as a grid mapping. Select each other dim first, such
    as with `.isel(time=0)`.

    A source of a `DataArray` has one array. `source.to_expr()` is the array, and
    `source[0]` is its first band. Unpack the source to get its bands:
    `red, green, blue = source`.

    Python reads the window of each tile that the browser asks for, so the data can
    be in memory, in dask, or opened lazily from a store such as Zarr. For an
    expression, Python reads only the variables that the expression reads.

    The grid of the data comes from the 1-D coordinates of its spatial dims, which
    are the centers of the pixels, or from `transform`. Its CRS comes from `crs`, or
    from the metadata of the data: the GeoZarr attributes `proj:code`, `proj:wkt2`
    or `proj:projjson` of the Dataset or of each array, or a CF grid mapping, such
    as the coordinate `spatial_ref` that rioxarray writes. A source of a Dataset
    reads the grid mapping that a variable names, also where xarray keeps it as a
    data variable. xarray keeps the grid mapping of a netCDF or Zarr file as a
    coordinate of a DataArray only with `decode_coords="all"`. With no CRS in the
    metadata, the CRS is `EPSG:4326` for spatial dims named like longitude and
    latitude. A longitude of 0 to 360 is moved to -180 to 180. A tile is a whole
    number of chunks of the first array, of at least 256 pixels, and 512 pixels for
    an array with no chunks.

    A GeoZarr multiscale tree is a source too, with
    [from_datatree][lonboard.raster.XarraySource.from_datatree]: the source has one
    level for each level of the tree. The map reads the coarse levels when it is
    zoomed out, and the fine levels when it is zoomed in.

    A layer of the source has a default `min_zoom`, below which the map asks for no
    tile: at that zoom one tile of the data covers a quarter of its size on the
    screen. For a tree, this is a tile of its coarsest level. Give `min_zoom` to the
    layer to draw at a smaller zoom.

    For an expression, each array of the source has its data type: `int8`, `int16`,
    `int32`, `uint8`, `uint16`, `uint32` or `float32`, and `float64` read as
    `float32`. Give `dtype` for a data type that the browser does not read, such as
    `int64`. A pixel that is not finite is not valid, such as the NaN that xarray
    gives for a missing value when it decodes the data. For data that xarray did not
    decode, the value of the CF attribute `_FillValue` or `missing_value` of an
    array, which marks missing data, is the nodata value of the array. The source
    does not read `valid_min`, `valid_max` or `valid_range`, as xarray does not.

    The `fill_value` of a Zarr array is not a nodata value: it is the value of an
    element that is not stored, and the source does not read it. For a Zarr v2
    store, xarray gives that `fill_value` as `_FillValue`, unless the store is opened
    with `use_zarr_fill_value_as_mask=False`.

    A callback gets each tile as the window of the data, with its coordinates, in the
    data type of each array: a `Dataset` of each variable of a source of a `Dataset`
    or of a tree, and a `DataArray` for a source of a `DataArray`. Python loads each
    variable of the window before the callback runs. To load fewer variables, select
    them first, such as with `ds[["air"]]`.

    !!! warning
        Expressions are experimental. This API can change in a later version.

    **Example:**

    Draw the air temperature of the xarray tutorial in gray, with an expression:

    ```py
    import raster_expr as rx
    import xarray as xr

    from lonboard import Map, RasterLayer
    from lonboard.raster import XarraySource

    ds = xr.tutorial.open_dataset("air_temperature").isel(time=0)
    source = XarraySource(ds)
    kelvin = source["air"]
    value = rx.clip((kelvin - 230.0) / 80.0 * 255.0, min=0.0, max=255.0)
    gray = value.astype("uint32")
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

    def render(tile: xr.Dataset) -> EncodedImage:
        kelvin = tile["air"].values
        rgba = colormaps["viridis"]((kelvin - 230.0) / 80.0, bytes=True)
        buffer = io.BytesIO()
        Image.fromarray(rgba).save(buffer, format="PNG")
        return EncodedImage(data=buffer.getvalue(), media_type="image/png")

    layer = RasterLayer(XarraySource(ds), render=render)
    ```
    """

    @overload
    def __init__(
        self: XarraySource[xr.Dataset],
        data: xr.Dataset,
        /,
        *,
        crs: CRS | str | int | None = None,
        transform: Affine | None = None,
        dtype: StorageType | None = None,
    ) -> None: ...

    @overload
    def __init__(
        self: XarraySource[xr.DataArray],
        data: xr.DataArray,
        /,
        *,
        crs: CRS | str | int | None = None,
        transform: Affine | None = None,
        dtype: StorageType | None = None,
    ) -> None: ...

    def __init__(
        self,
        data: xr.Dataset | xr.DataArray,
        /,
        *,
        crs: CRS | str | int | None = None,
        transform: Affine | None = None,
        dtype: StorageType | None = None,
    ) -> None:
        """Make a source of a Dataset or of a DataArray.

        Args:
            data: A `Dataset` whose data variables have the dims `(y, x)` or
                `(band, y, x)`, or a `DataArray` with these dims. Select each other
                dim first, such as with `.isel(time=0)`.

        Keyword Args:
            crs: The coordinate reference system of the data, as anything that
                [pyproj.CRS.from_user_input][pyproj.crs.CRS.from_user_input] takes.
                By default, the source reads it from the data.
            transform: The [`affine.Affine`](https://github.com/rasterio/affine)
                from the edges of the pixels to `crs`. By default, the source
                computes it from the coordinates of the spatial dims, which must be
                evenly spaced.
            dtype: The data type of the tiles of an expression, for each array of
                the source, such as `"float32"` or `"int32"` for an array of
                `int64`. Each tile is cast to it after its window is read, so the
                source reads no more of the data. `"float32"` rounds each value to
                its nearest `float32`. An integer type refuses a tile with a value
                that the type does not hold, with an error on the map. The nodata
                value of an array gets the same cast. A callback gets the tiles as
                they are.

        Raises:
            TypeError: If `data` is neither a `Dataset` nor a `DataArray`.
            ValueError: If the dims of an array are not `(y, x)` or `(band, y, x)`,
                or if a Dataset has no such array, arrays on two grids, or the name
                of a variable that is not a string. If the source finds no CRS, two
                CRSs or no regular grid, or if `dtype` is not a data type of an
                expression or casts a float to an integer. Also if the metadata of
                an array states two CRSs, or names a grid mapping that the data
                does not have or that gives no CRS.
            ImportError: If xarray or affine is not installed.

        """
        _require_xarray()
        import xarray as xr

        name = f"xarray-{next(_SOURCE_NUMBERS)}"
        form: _OneArray | _Variables
        match data:
            # A Dataset: an array for each variable, with the name of the variable.
            case xr.Dataset():
                data = grid_mapping_coords(data)
                variables = dataset_variables(data)
                level = data[list(variables)]
                form = _variables_form(variables, name=name, dtype=dtype)
            # A DataArray: its one array, as a Dataset of one variable.
            case xr.DataArray():
                spatial_dims(data)
                level = data.to_dataset(name=_ARRAY)
                array = _array_of(
                    data,
                    key=_ARRAY,
                    input_name=name,
                    subject="The DataArray",
                    dtype=dtype,
                )
                form = _OneArray(array=array, name=data.name)
            # Neither: an error, which names `from_datatree` for a tree.
            case _:
                raise _not_xarray_data_err(data, xr)

        crs = CRS.from_user_input(crs) if crs is not None else dataset_crs(level)
        y_dim, x_dim = spatial_dims(next(iter(level.data_vars.values())))

        # A transform places the data, and its coordinates are not read.
        if transform is None:
            if crs.is_geographic:
                level = roll_longitude(level, x_dim)
            transform = coordinate_transform(level, y_dim, x_dim)

        self._init_levels([level], [transform], crs=crs, form=form)

    @classmethod
    def from_datatree(
        cls,
        tree: xr.DataTree,
        /,
        *,
        crs: CRS | str | int | None = None,
        dtype: StorageType | None = None,
    ) -> XarraySource[xr.Dataset]:
        """Make a source of a GeoZarr multiscale tree, with one level for each level of the tree.

        The root of the tree has the attribute `multiscales` of the
        [multiscales convention](https://github.com/zarr-conventions/multiscales),
        whose `layout` names the group of each level. The group of a level holds its
        arrays as data variables, as a `Dataset` does, and the source has an array
        for each variable. Each level has the variables of the others, with the
        same dims, data type and missing values.

        The grid of a level comes from the `spatial:transform` of its item of the
        layout, or from the coordinates of the level, as for a `Dataset`. A tile is
        a whole number of chunks of its level. Unlike for a `Dataset`, the source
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
        source = XarraySource.from_datatree(tree)
        elevation = source["DEM"]
        value = rx.clip(elevation / 4000.0 * 255.0, min=0.0, max=255.0)
        gray = value.astype("uint32")
        layer = RasterLayer(source, render=rx.rgb(gray, gray, gray))
        m = Map(layer)
        ```

        Args:
            tree: A `DataTree` of a multiscale group, such as from
                [xarray.open_datatree][] with `engine="zarr"`.

        Keyword Args:
            crs: The coordinate reference system of the levels, as anything that
                [pyproj.CRS.from_user_input][pyproj.crs.CRS.from_user_input] takes.
                By default, the source reads it from the GeoZarr attributes
                `proj:code`, `proj:wkt2` or `proj:projjson` of the root of the tree,
                or from the group of a level, as for a `Dataset`.
            dtype: The data type of the tiles of an expression, as for a `Dataset`.

        Returns:
            The source.

        Raises:
            TypeError: If `tree` is not a `DataTree`.
            ValueError: If the root of `tree` has no `multiscales` layout, if the
                layout names a level that is not a group of the tree, or if a level
                has no data variable with the dims `(y, x)` or `(band, y, x)`. If two
                levels differ in their variables, or in the dims, data type or
                missing values of a variable, or have one pixel size. If the
                `spatial:transform` of a level is not six numbers of the
                registration `"pixel"`, or if a level has neither a
                `spatial:transform` nor a regular grid. If the source finds no CRS
                or two, or if the metadata of a level names a grid mapping that it
                does not have, or if `dtype` is not a data type of an expression or
                casts a float to an integer.
            ImportError: If xarray or affine is not installed.

        """
        _require_xarray()
        import xarray as xr

        if not isinstance(tree, xr.DataTree):
            raise _not_a_data_tree_err(tree, xr)

        levels = multiscale_levels(tree)
        _check_levels(levels)
        crs = CRS.from_user_input(crs) if crs is not None else tree_crs(tree, levels[0])
        form = _variables_form(
            dataset_variables(levels[0].dataset),
            name=f"xarray-{next(_SOURCE_NUMBERS)}",
            dtype=dtype,
        )

        # `__init__` takes a Dataset or a DataArray. So this method makes the
        # instance with `__new__`, and then sets its levels.
        source = XarraySource.__new__(XarraySource)
        source._init_levels(  # noqa: SLF001
            [level.dataset for level in levels],
            [level.transform for level in levels],
            crs=crs,
            form=form,
        )

        return source

    def _init_levels(
        self,
        levels: list[xr.Dataset],
        transforms: list[Affine],
        *,
        crs: CRS,
        form: _OneArray | _Variables,
    ) -> None:
        """Set the levels of the source: a Dataset of its arrays and a transform for each level.

        The levels can be in any order, and each one has the arrays of `form`.
        """
        # The tile size of a level follows the chunks of its first array.
        firsts = [next(iter(level.data_vars.values())) for level in levels]
        y_dim, x_dim = spatial_dims(firsts[0])
        tiles = [
            level_for(
                first,
                y_dim,
                x_dim,
                transform,
                chunk_tile_size(first, y_dim, x_dim),
            )
            for first, transform in zip(firsts, transforms, strict=True)
        ]
        self._tileset = AffineTileset(tiles, crs=crs)

        # The `z` of a tile is the index of its level in the tileset, which has the
        # coarsest level first. So the Datasets have the order of its levels.
        self._levels = [levels[tiles.index(tile)] for tile in self._tileset.levels]
        self._form = form
        self._arrays = {array.input_name: array for array in _arrays_of(form)}
        self._y_dim = y_dim
        self._x_dim = x_dim

        # `load_async` would compute an array of dask on the event loop.
        self._loader = WindowLoader(
            use_async=all(
                da.chunks is None for level in levels for da in level.data_vars.values()
            ),
        )

        coarsest = self._tileset.levels[0]
        self._bounds = wgs84_bounds(coarsest, crs)
        self._center = (
            (self._bounds.minx + self._bounds.maxx) / 2,
            (self._bounds.miny + self._bounds.maxy) / 2,
        )
        mpu = meters_per_unit(crs)
        self._min_zoom = default_min_zoom(coarsest, mpu, self._center[1])

    def to_expr(self) -> Expr:
        """Return the array of a source of a DataArray as a raster-expr expression: the whole array of a tile.

        For an array of `(band, y, x)`, the expression has each band. To get one
        band, index or unpack the source: `source[0]` is the first band, and
        `red, green, blue = source` gives the bands of an array of three.

        Returns:
            The expression, of [raster-expr](https://pypi.org/project/raster-expr/).

        Raises:
            TypeError: If the source is of a `Dataset` or of a tree, which has an
                array for each variable.
            ImportError: If raster-expr is not installed.
            ValueError: If the browser does not read the data type of the array and
                the source has no `dtype`, or if the attributes `_FillValue` and
                `missing_value` of the array give two values.
            OverflowError: If the value of `_FillValue` or `missing_value` does not
                fit the data type of the input, such as `-9999` for `uint8`.

        """
        match self._form:
            # A DataArray: its one array.
            case _OneArray(array=array):
                return array.to_expr()
            # A Dataset or a tree: an array for each variable, and none of its own.
            case _Variables(arrays=arrays):
                raise _no_one_array_err(arrays)

    def __getitem__(
        self,
        key: str | SupportsIndex | tuple[SupportsIndex, ...],
        /,
    ) -> Expr:
        """Return the array of a variable, or a part of the array of a source of a DataArray.

        For a source of a `Dataset` or of a tree, `source["air"]` is the array of
        the variable `air`. For a source of a `DataArray`, `source[0]` is the first
        band of its array, as `source.to_expr()[0]` is.

        Raises:
            KeyError: If the source of a `Dataset` or of a tree has no variable of
                the name `key`.
            TypeError: If `key` is not a string for a source of a `Dataset` or of a
                tree, or is a string for a source of a `DataArray`.
            ValueError: If the browser does not read the data type of the array and
                the source has no `dtype`, or if the attributes `_FillValue` and
                `missing_value` of the array give two values.
            OverflowError: If the value of `_FillValue` or `missing_value` does not
                fit the data type of the input, such as `-9999` for `uint8`.
            ImportError: If raster-expr is not installed.

        """
        match self._form:
            # A DataArray: a part of its one array, such as a band.
            case _OneArray(array=array):
                if isinstance(key, str):
                    raise TypeError(
                        f"A source of a DataArray has one array, with no name of a variable, and not the variable {key!r}. Index its bands with source[0], or make the source of a Dataset to index its variables by name: XarraySource(ds)",
                    )

                return array.to_expr()[key]
            # A Dataset or a tree: the array of a variable.
            case _Variables(arrays=arrays):
                if not isinstance(key, str):
                    raise _no_one_array_err(arrays)

                found = arrays.get(key)
                if found is None:
                    raise KeyError(
                        f"The source has no variable {key!r}. Its variables are {', '.join(map(repr, arrays))}: each data variable with the dims (y, x) or (band, y, x).",
                    )

                return found.to_expr()

    def __contains__(self, key: object, /) -> bool:
        """Return whether the source has a variable of the name `key`.

        A source of a `DataArray` has no variable by name.
        """
        match self._form:
            # A DataArray: one array, with no name of a variable.
            case _OneArray():
                return False
            # A Dataset or a tree: an array for each variable.
            case _Variables(arrays=arrays):
                return key in arrays

    def _input(self, name: str) -> Input | None:
        from raster_expr.client import Program

        array = self._arrays.get(name)
        if array is None:
            return None

        # A program gives each array that it reads as an `Input`. A plane of an
        # array is a program of its own: the whole array of `(y, x)`, and one band
        # of an array of `(band, y, x)`.
        expr = array.to_expr()
        plane = expr if array.band_count is None else expr[0]
        return Program(plane.astype("float32")).inputs[name]

    async def _fetch_tile(self, x: int, y: int, z: int) -> TileT:
        window = await self._load_window(self._levels[z], x, y, z)
        tile: xr.DataArray | xr.Dataset
        match self._form:
            # A DataArray: the window of the array, with the name of the DataArray.
            case _OneArray(name=name):
                tile = window[_ARRAY].rename(name)
            # A Dataset or a tree: the window of each variable.
            case _Variables():
                tile = window

        # The form of a source follows the type of its data, as `TileT` does.
        return cast("TileT", tile)

    async def _fetch_arrays(
        self,
        x: int,
        y: int,
        z: int,
        names: Sequence[str],
    ) -> TileArrays:
        arrays = []
        for name in names:
            array = self._arrays.get(name)
            if array is None:
                raise _no_array_err(name)

            arrays.append(array)

        # The window of the arrays that the shader reads, and of no other array.
        data = self._levels[z][[array.key for array in arrays]]
        window = await self._load_window(data, x, y, z)
        return TileArrays(
            width=window.sizes[self._x_dim],
            height=window.sizes[self._y_dim],
            arrays=tuple(
                array.tile_array(window[array.key].values) for array in arrays
            ),
            masks=(),
        )

    async def _load_window(
        self,
        data: xr.Dataset,
        x: int,
        y: int,
        z: int,
    ) -> xr.Dataset:
        """Load the window of the tile at column `x` and row `y` of the level `z`.

        `data` is the Dataset of the level `z`, or of some of its arrays.
        """
        level = self._tileset.levels[z]
        rows = slice(y * level.tile_height, (y + 1) * level.tile_height)
        columns = slice(x * level.tile_width, (x + 1) * level.tile_width)
        window = data.isel({self._y_dim: rows, self._x_dim: columns})
        return await self._loader.load(window)


def _variables_form(
    variables: Mapping[str, xr.DataArray],
    *,
    name: str,
    dtype: StorageType | None,
) -> _Variables:
    """Return the form of a source of the variables `variables`, whose name is `name`."""
    return _Variables(
        arrays={
            key: _array_of(
                da,
                key=key,
                input_name=f"{name}/{key}",
                subject=f"The variable {key!r}",
                dtype=dtype,
            )
            for key, da in variables.items()
        },
    )


def _arrays_of(form: _OneArray | _Variables) -> list[_Array]:
    """Return each array of a source of the form `form`."""
    match form:
        # A DataArray: its one array.
        case _OneArray(array=array):
            return [array]
        # A Dataset or a tree: the array of each variable.
        case _Variables(arrays=arrays):
            return list(arrays.values())


def _array_of(
    da: xr.DataArray,
    *,
    key: Hashable,
    input_name: str,
    subject: str,
    dtype: StorageType | None,
) -> _Array:
    """Return an array of a source: the array `da`, as an input of the name `input_name`."""
    return _Array(
        key=key,
        input_name=input_name,
        subject=subject,
        band_count=da.sizes[BAND_DIM] if da.ndim == 3 else None,
        dtype=da.dtype,
        cast=None if dtype is None else _cast_type(da.dtype, dtype, subject),
        missing_values=_missing_values(da.attrs),
    )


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


def _not_xarray_data_err(data: object, xr: Any) -> TypeError:
    """Return the error of a value that is neither a `Dataset` nor a `DataArray`."""
    message = f"XarraySource takes an xarray Dataset or DataArray, and not {type(data).__name__!r}"
    if isinstance(data, xr.DataTree):
        message += ". Make the source of a multiscale tree with XarraySource.from_datatree(tree)"

    return TypeError(message)


def _not_a_data_tree_err(tree: object, xr: Any) -> TypeError:
    """Return the error of a value that is not a `DataTree`."""
    message = f"XarraySource.from_datatree takes an xarray DataTree, and not {type(tree).__name__!r}"
    if isinstance(tree, (xr.Dataset, xr.DataArray)):
        message += (
            ". Make the source of a Dataset or of a DataArray with XarraySource(data)"
        )

    return TypeError(message)


def _no_one_array_err(arrays: Mapping[str, _Array]) -> TypeError:
    """Return the error of a call of one array on a source of a Dataset or of a tree."""
    name = next(iter(arrays))
    return TypeError(
        f"A source of a Dataset has an array for each variable, and no array of its own. Get the array of a variable by its name, such as source[{name!r}], and a band of it with source[{name!r}][0].",
    )


def _check_levels(levels: list[MultiscaleLevel]) -> None:
    """Raise a `ValueError` if a variable of two levels of a tree differs in its data type or missing values.

    An expression reads a variable of each level of a tree as one input, which has
    one data type and one nodata value.
    """
    first, *others = levels
    for level in others:
        for key, da in level.dataset.data_vars.items():
            first_da = first.dataset[key]
            if da.dtype != first_da.dtype:
                raise ValueError(
                    f"The variable {key!r} of the level {level.asset!r} of the tree has the data type {da.dtype}, and of the level {first.asset!r} {first_da.dtype}. Each level of a multiscale tree has one data type for a variable.",
                )

            missing_values = _missing_values(da.attrs)
            first_missing_values = _missing_values(first_da.attrs)
            if missing_values != first_missing_values:
                raise ValueError(
                    f"The variable {key!r} of the level {level.asset!r} of the tree has the missing values {missing_values} in its attributes _FillValue and missing_value, and of the level {first.asset!r} {first_missing_values}. Each level of a multiscale tree has the same missing values for a variable.",
                )


def _cast_type(dtype: np.dtype, cast: Any, subject: str) -> StorageType:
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
                f"XarraySource does not cast the data type {dtype} of {subject[0].lower()}{subject[1:]} to {storage_type}. Cast the values of a tile in the expression, such as with .astype(...), or draw it with a render callback.",
            )

        return storage_type

    raise ValueError(
        f"dtype must be a data type of an expression: {', '.join(get_args(StorageType))}, and not {cast!r}",
    )


def _no_storage_type_err(dtype: np.dtype, subject: str) -> ValueError:
    """Return the error of an array whose data type the browser does not read."""
    message = f"{subject} has the data type {dtype}, which the browser does not read for an expression."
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

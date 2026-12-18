from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from functools import cached_property
from typing import (
    TYPE_CHECKING,
    Any,
    Generic,
    Literal,
    SupportsIndex,
    TypeVar,
    get_args,
)
from uuid import uuid4

import numpy as np

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

    from numpy.typing import NDArray
    from raster_expr import Expr
    from raster_expr.client import Input, Program

    from lonboard._geoarrow.ops import Bbox
    from lonboard.raster._models import AffineTileset


T = TypeVar("T")
"""The type of a tile that a source fetches."""

StorageType = Literal["int8", "int16", "int32", "uint8", "uint16", "uint32", "float32"]
"""A storage type of raster-expr: a data type that the array of an input of an expression has.

A callback as `render` is Python code, and it can read a tile of any data type.
"""


@dataclass(frozen=True)
class TileMask:
    """The mask of an array of a tile, as the page uploads it."""

    name: str
    """The name of the mask that an input of the expression has."""

    data: NDArray[np.uint8]
    """One byte for each pixel, C-contiguous: 0 where the pixel is not valid.

    This is the sense of GDAL and rasterio. `numpy.ma` has the opposite sense.
    """


@dataclass(frozen=True)
class TileArray:
    """One array of a tile, as the page uploads it."""

    name: str
    """The name of the input that reads the array."""

    data: NDArray[Any]
    """The elements of the array, C-contiguous, in the order of `axes`."""

    axes: tuple[int | Literal["y", "x"], ...]
    """The axes of `data`, in the order of its bytes.

    `"y"` and `"x"` are the rows and the columns of the tile, and a number is the
    length of another axis, such as the bands.
    """

    mask: TileMask | None = None
    """The mask of the array, or `None` for an array with no mask."""


@dataclass(frozen=True)
class TileArrays:
    """The arrays of one tile, which the page runs an expression on."""

    width: int
    """The width of the tile in pixels."""

    height: int
    """The height of the tile in pixels."""

    arrays: tuple[TileArray, ...]
    """Each array of the tile, with its mask."""


class RasterSource(ABC, Generic[T]):
    """The data of a raster layer: its tile grid, its tiles, and their array.

    There is a subclass for each kind of data, such as
    [COGSource][lonboard.raster.COGSource] and
    [XarraySource][lonboard.raster.XarraySource]. Give a source and an expression of
    its bands, or a callback, to [RasterLayer][lonboard.RasterLayer].

    Index or unpack a source to get the parts of its array, such as the bands of a
    GeoTIFF: `red, green, blue, nir = source`, or `source[3]`. `source.to_expr()` is
    the whole array.

    !!! warning
        Expressions are experimental. This API can change in a later version.
    """

    _names: tuple[str, ...]
    """The name of each array of this source, which is the name of its `rx.input`."""

    _tileset: AffineTileset
    """The tile grid of the data, with its coordinate reference system."""

    _bounds: Bbox
    """The bounds of the data, in WGS84 degrees."""

    _center: tuple[float, float]
    """The center of the data, in WGS84 degrees."""

    _min_zoom: int = 0
    """The default `min_zoom` of a layer of the source, for a caller that gives none.

    Below this zoom the layer asks for no tile. 0, the default of the layer, asks for
    tiles at each zoom. A source whose coarsest level has many small tiles gives a
    larger zoom, because a map zoomed out would ask for each tile of that level.
    """

    # A cached property, so that a source which is made with `__new__` has one too.
    @cached_property
    def _id(self) -> str:
        """A random identifier of this source, for the keys of its arrays in a cache.

        The name of an array is not enough, because the names of a new kernel are
        those of an old one.
        """
        return str(uuid4())

    @abstractmethod
    def to_expr(self) -> Expr:
        """Return this source as a raster-expr expression: the whole array of a tile.

        Index or unpack the source to get one part of the array, such as a band.
        """

    def __getitem__(
        self,
        index: SupportsIndex | tuple[SupportsIndex, ...],
        /,
    ) -> Expr:
        """Return a part of the array of this source, such as one band.

        `source[3]` is `source.to_expr()[3]`.
        """
        return self.to_expr()[index]

    def __iter__(self) -> Iterator[Expr]:
        """Iterate over the parts of the array of this source, such as its bands."""
        return iter(self.to_expr())

    def __len__(self) -> int:
        """Return the count of the parts of the array of this source."""
        return len(self.to_expr())

    @abstractmethod
    def _input(self, name: str) -> Input | None:
        """Return the array of this name, as a program reads it, or `None` if this source gives no such array."""

    def _check_program(self, program: Program) -> None:
        """Raise a `ValueError` if `program` reads an array that this source does not give.

        Such an array is the array of another source, or an input of `rx.input` with
        another name or other parts. The page would draw no tile for it, or wrong
        colors for another nodata value.
        """
        for name, array in program.inputs.items():
            given = self._input(name)
            if given is None:
                raise ValueError(
                    f'The expression reads the array "{name}", which this source does not give: the array of another source, or an input of rx.input. An expression of one layer reads the tiles of one source only.',
                )
            if array != given:
                raise ValueError(
                    f'The expression reads the array "{name}" with {_describe(array)}, and the source gives it with {_describe(given)}',
                )

    @abstractmethod
    async def _fetch_tile(self, x: int, y: int, z: int, names: Sequence[str]) -> T:
        """Fetch the tile at column `x` and row `y` of the level `z` of the grid.

        This is the one method of a source that reads data. The tile has the arrays of
        the names `names`, which are some or all of `_names`. A callback gets the tile
        as it is, and `_tile_arrays` gives its arrays for an expression.
        """

    @abstractmethod
    def _tile_arrays(self, tile: T) -> TileArrays:
        """Return each array of a tile, in the order of the bytes of its input."""

    async def _fetch_arrays(
        self,
        x: int,
        y: int,
        z: int,
        names: Sequence[str],
    ) -> TileArrays:
        """Fetch the arrays of the names `names` of a tile, for an expression.

        Raises:
            ValueError: If this source gives no array of a name of `names`.

        """
        for name in names:
            if name not in self._names:
                raise ValueError(
                    f'The page asks for the array "{name}" of a tile, which this source does not give',
                )

        return self._tile_arrays(await self._fetch_tile(x, y, z, names))


def _storage_type_of(dtype: np.dtype) -> StorageType | None:
    """Return the storage type that a source gives for a data type, or `None` if none."""
    # The browser has no 64-bit float, so a source converts each tile to `float32`.
    if dtype == np.float64:
        return "float32"

    for storage_type in get_args(StorageType):
        if dtype == storage_type:
            return storage_type

    return None


def _require_raster_expr() -> None:
    """Raise an `ImportError` that says how to install raster-expr, if it is missing."""
    try:
        import raster_expr  # noqa: F401
    except ImportError as error:
        raise ImportError(
            "An expression of a RasterLayer needs the package raster-expr.\n"
            "Run `pip install 'lonboard[raster]'`.",
        ) from error


def _describe(array: Input) -> str:
    """Return the parts of an array, as the keywords of `rx.input` give them."""
    import raster_expr as rx

    dims = ", ".join(
        f'("{name}", {"rx.Y" if axis is rx.Y else "rx.X" if axis is rx.X else axis})'
        for name, axis in array.dims
    )
    return f'dtype="{array.dtype}", nodata={array.nodata!r}, mask={array.mask!r}, dims=[{dims}]'

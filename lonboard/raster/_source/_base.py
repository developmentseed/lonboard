from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Generic, Literal, SupportsIndex, TypeVar

if TYPE_CHECKING:
    from collections.abc import Iterator

    import numpy as np
    from morecantile import TileMatrixSet
    from numpy.typing import NDArray
    from pyproj import CRS
    from raster_expr import Expr
    from raster_expr.client import Input, Program

    from lonboard._geoarrow.ops import Bbox


T = TypeVar("T")
"""The type of a tile that a source fetches."""

StorageType = Literal["int8", "int16", "int32", "uint8", "uint16", "uint32", "float32"]
"""The data type of an array that the page can run an expression on."""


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


@dataclass(frozen=True)
class TileMask:
    """One mask of a tile, as the page uploads it."""

    name: str
    """The name of the mask that an input of the expression has."""

    data: NDArray[np.uint8]
    """One byte for each pixel, C-contiguous: 0 where the pixel is not valid.

    This is the sense of GDAL and rasterio. `numpy.ma` has the opposite sense.
    """


@dataclass(frozen=True)
class TileArrays:
    """The arrays of one tile, which the page runs an expression on."""

    width: int
    """The width of the tile in pixels."""

    height: int
    """The height of the tile in pixels."""

    arrays: tuple[TileArray, ...]
    """Each array of the tile."""

    masks: tuple[TileMask, ...]
    """Each mask of the tile."""


class RasterSource(ABC, Generic[T]):
    """The data of a raster layer: its tile grid, its tiles, and their array.

    There is a subclass for each kind of data, such as
    [COGSource][lonboard.raster.COGSource]. Give a source and an expression
    of its bands to [RasterLayer][lonboard.RasterLayer].

    Index or unpack a source to get the parts of its array, such as the bands of a
    GeoTIFF: `red, green, blue, nir = source`, or `source[3]`. `source.to_expr()` is
    the whole array.

    !!! warning
        Expressions are experimental. This API can change in a later version.
    """

    _tile_matrix_set: TileMatrixSet
    """The tile grid of the data."""

    _crs: CRS
    """The coordinate reference system of the tile grid."""

    _bounds: Bbox
    """The bounds of the data, in WGS84 degrees."""

    _center: tuple[float, float]
    """The center of the data, in WGS84 degrees."""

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
    def _inputs(self) -> dict[str, Input]:
        """Return each array of this source, as a program reads it, by its name."""

    def _check_program(self, program: Program) -> None:
        """Raise a `ValueError` if `program` reads an array that this source does not give.

        Such an array is the array of another source, or an input of `rx.input` with
        another name or other parts. The page would draw no tile for it, or wrong
        colors for another nodata value.
        """
        arrays = self._inputs()
        for name, array in program.inputs.items():
            given = arrays.get(name)
            if given is None:
                raise ValueError(
                    f'The expression reads the array "{name}", which this source does not give: the array of another source, or an input of rx.input. An expression of one layer reads the tiles of one source only.',
                )
            if array != given:
                raise ValueError(
                    f'The expression reads the array "{name}" with {_describe(array)}, and the source gives it with {_describe(given)}',
                )

    @abstractmethod
    async def _fetch_tile(self, x: int, y: int, z: int) -> T:
        """Fetch the tile at column `x` and row `y` of the level `z` of the grid."""

    @abstractmethod
    def _tile_arrays(self, tile: T) -> TileArrays:
        """Return the arrays of a tile, in the order of the bytes of the input."""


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

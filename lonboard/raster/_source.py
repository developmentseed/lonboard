from __future__ import annotations

import itertools
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Generic, Literal, TypeVar, get_args

import numpy as np
from pyproj.transformer import Transformer

from lonboard._geoarrow.ops import Bbox

if TYPE_CHECKING:
    from async_geotiff import GeoTIFF, Overview, Tile
    from morecantile import TileMatrixSet
    from numpy.typing import NDArray
    from pyproj import CRS
    from raster_expr import Expr
    from raster_expr.client import Input, Program

T = TypeVar("T")
"""The type of a tile that a source fetches."""

StorageType = Literal["int8", "int16", "int32", "uint8", "uint16", "uint32", "float32"]
"""The data type of an array that the page can run an expression on."""

Dimension = Literal["y", "x", "band"]
"""A dimension of the array of a GeoTIFF: its rows, its columns or its bands."""

_SOURCE_NUMBERS = itertools.count()
"""The number of each new source, which makes the names of its input and its mask."""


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
    """One byte for each pixel, C-contiguous: 0 where the pixel is not valid."""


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
    """The data of a raster layer: its tile grid, its tiles, and their input.

    There is a subclass for each kind of data, such as
    [GeoTIFFSource][lonboard.raster.GeoTIFFSource]. Give a source and an expression
    of its input to [RasterLayer][lonboard.RasterLayer].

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
    def input(self) -> Expr:
        """Return the input of an expression that reads the tiles of this source."""

    @abstractmethod
    def _inputs(self) -> dict[str, Input]:
        """Return each array of this source, as a program reads it, by its name."""

    def _check_program(self, program: Program) -> None:
        """Raise a `ValueError` if `program` reads an array that this source does not give.

        Such an array is the input of another source, or an input of `rx.input` with
        another name or other parts. The page would draw no tile for it, or wrong
        colors for another nodata value.
        """
        arrays = self._inputs()
        for name, array in program.inputs.items():
            given = arrays.get(name)
            if given is None:
                raise ValueError(
                    f'The expression reads the input "{name}", which this source does not give: the input of another source, or an input of rx.input. An expression of one layer reads the tiles of one source only.',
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


class GeoTIFFSource(RasterSource["Tile"]):
    """A GeoTIFF, as a source of a [RasterLayer][lonboard.RasterLayer].

    The input of the source is one array with the bands of the GeoTIFF, in the data
    type of the file. A `float64` file is read as `float32`, because the browser has
    no 64-bit float: the source converts each tile, and the nodata value of the file.
    A value that `float32` cannot hold becomes an infinity, and a pixel that is not
    finite is not valid. A pixel with the nodata value of the file is not valid, and
    so is a pixel that the internal mask of the file marks as not valid. An alpha
    band of the file is one band of the input, as each other band is, and it does
    not make a pixel not valid.

    The input of each source has a name of its own, so an expression of two sources
    reads two arrays.

    !!! warning
        Expressions are experimental. This API can change in a later version.

    **Example:**

    ```py
    import raster_expr as rx
    from async_geotiff import GeoTIFF
    from obstore.store import HTTPStore

    from lonboard import Map, RasterLayer
    from lonboard.raster import GeoTIFFSource

    store = HTTPStore("https://naipeuwest.blob.core.windows.net/naip/v002/co/2023/co_030cm_2023/38104")
    geotiff = await GeoTIFF.open("m_3810401_ne_13_030_20231010_20240104.tif", store=store)

    naip = GeoTIFFSource(geotiff)
    red, green, blue, nir = naip.input()
    layer = RasterLayer(naip, render_tile=rx.rgb(nir, red, green))
    m = Map(layer)
    ```
    """

    def __init__(self, geotiff: GeoTIFF, /) -> None:
        """Make a source of a GeoTIFF.

        Args:
            geotiff: A GeoTIFF instance from [Async-GeoTIFF](https://developmentseed.org/async-geotiff/latest/).

        Raises:
            ValueError: If the data type of the GeoTIFF is not one of `int8`,
                `int16`, `int32`, `uint8`, `uint16`, `uint32`, `float32` and
                `float64`. Also if the file is not pixel-interleaved or
                band-interleaved, or if the full-resolution image has an internal
                mask and an overview has none, or the reverse.

        """
        from async_geotiff.enums import Interleaving
        from async_geotiff.tms import generate_tms

        self._geotiff = geotiff
        self._dtype = _storage_type(geotiff.dtype)

        # The nodata value of a `float64` file gets the conversion of its pixels, so
        # that a pixel with the nodata value still equals it. A value that `float32`
        # cannot hold becomes an infinity for both.
        self._nodata = geotiff.nodata
        if self._nodata is not None and geotiff.dtype == np.float64:
            with np.errstate(over="ignore"):
                self._nodata = float(np.float32(self._nodata))

        self._name = f"geotiff-{next(_SOURCE_NUMBERS)}"
        self._mask_name = f"{self._name}-mask"

        self._dimensions: tuple[Dimension, ...]
        match geotiff.interleaving:
            # The bands of a pixel are next to each other.
            case Interleaving.PIXEL:
                self._dimensions = ("y", "x", "band")

            # Each band is one plane.
            case Interleaving.BAND:
                self._dimensions = ("band", "y", "x")

            # An interleaving that Async-GeoTIFF reads in a later version, such as
            # the tile interleaving of GDAL.
            case other:
                raise ValueError(
                    f"The GeoTIFF has the interleaving {other}, and a source reads only pixel and band interleaving",
                )

        # Overviews are listed finest first, and the grid has the coarsest level
        # first.
        self._images: list[GeoTIFF | Overview] = [
            *reversed(geotiff.overviews),
            geotiff,
        ]
        self._has_mask = _has_mask(geotiff)
        self._tile_matrix_set = generate_tms(geotiff)
        self._crs = geotiff.crs

        transformer = Transformer.from_crs(geotiff.crs, "EPSG:4326", always_xy=True)
        min_x, min_y, max_x, max_y = transformer.transform_bounds(*geotiff.bounds)
        self._bounds = Bbox(min_x, min_y, max_x, max_y)
        self._center = (min_x + (max_x - min_x) / 2, min_y + (max_y - min_y) / 2)

    def input(self) -> Expr:
        """Return the input of an expression that reads the tiles of this GeoTIFF.

        Index or unpack the input to get its bands: `red, green, blue, nir =
        source.input()` for a file of four bands, or `source.input()[3]` for its
        fourth band.

        Returns:
            The input, as an expression of [raster-expr](https://pypi.org/project/raster-expr/).

        Raises:
            ImportError: If raster-expr is not installed.

        """
        _require_raster_expr()
        import raster_expr as rx

        dims = [
            (
                name,
                rx.Y if name == "y" else rx.X if name == "x" else self._geotiff.count,
            )
            for name in self._dimensions
        ]
        return rx.input(
            self._name,
            dtype=self._dtype,
            nodata=self._nodata,
            mask=self._mask_name if self._has_mask else None,
            dims=dims,
        )

    def _inputs(self) -> dict[str, Input]:
        from raster_expr.client import Program

        # A program gives each array that it reads as an `Input`. One band of the
        # input of this source is a plane, which is a program of its own.
        band = self.input()[0].astype("float32")
        return Program(band).inputs

    async def _fetch_tile(self, x: int, y: int, z: int) -> Tile:
        return await self._images[z].fetch_tile(x, y, boundless=False)

    def _tile_arrays(self, tile: Tile) -> TileArrays:
        array = tile.array

        # Async-GeoTIFF gives the dimensions (band, y, x), as a view of the bytes of
        # the file. This transpose gives the dimensions of the input, which are in
        # the order of those bytes, so the array of a whole tile needs no copy. An
        # edge tile is clipped to the image, and it is copied to be contiguous. A
        # tile of a `float64` file is converted to `float32`, which is a copy too.
        order = [("band", "y", "x").index(name) for name in self._dimensions]
        data = np.ascontiguousarray(
            np.transpose(array.data, order),
            dtype=self._dtype,
        )
        axes = tuple(
            array.count if name == "band" else name for name in self._dimensions
        )

        masks: tuple[TileMask, ...] = ()
        if self._has_mask:
            # `__init__` checks that each image of the file has a mask.
            assert array.mask is not None

            # The mask is `True` where a pixel is valid, so its bytes are 1 there.
            mask = np.ascontiguousarray(array.mask).view(np.uint8)
            masks = (TileMask(name=self._mask_name, data=mask),)

        return TileArrays(
            width=array.width,
            height=array.height,
            arrays=(TileArray(name=self._name, data=data, axes=axes),),
            masks=masks,
        )


def _has_mask(geotiff: GeoTIFF) -> bool:
    """Return whether the full-resolution image and each overview have an internal mask.

    Raises:
        ValueError: If the full-resolution image has an internal mask and an overview
            has none, or the reverse.

    """
    has_mask = geotiff.mask_ifd is not None
    # The overviews are numbered from 1, finest first, as in the file.
    others = [
        str(number)
        for number, overview in enumerate(geotiff.overviews, start=1)
        if (overview.mask_ifd is not None) != has_mask
    ]
    if others:
        raise ValueError(
            f"The GeoTIFF has an internal mask, and its overviews {', '.join(others)} have none. A source reads a mask only from a file with a mask in each overview."
            if has_mask
            else f"The GeoTIFF has no internal mask, and its overviews {', '.join(others)} have one. A source reads a mask only from a file with a mask in each overview.",
        )

    return has_mask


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


def _storage_type(dtype: np.dtype | None) -> StorageType:
    """Return the storage type that a source gives for the data type of a GeoTIFF.

    Raises:
        ValueError: If a source does not read the data type.

    """
    # The browser has no 64-bit float, so a source converts each tile to `float32`.
    if dtype == np.float64:
        return "float32"

    for storage_type in get_args(StorageType):
        if dtype == storage_type:
            return storage_type

    raise ValueError(
        f"The GeoTIFF has the data type {dtype}, and a source reads only {', '.join(get_args(StorageType))}, and float64 as float32",
    )

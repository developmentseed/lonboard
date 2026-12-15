from __future__ import annotations

import itertools
from typing import TYPE_CHECKING, Literal, get_args

import numpy as np

from lonboard._geoarrow.ops import Bbox
from lonboard._geoarrow.ops.reproject import TransformerFromCRS
from lonboard.raster._models import AffineLevel, AffineTileset
from lonboard.raster._source._base import (
    RasterSource,
    StorageType,
    TileArray,
    TileArrays,
    TileMask,
    _no_array_err,
    _require_raster_expr,
    _storage_type_of,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from async_geotiff import GeoTIFF, Overview, Tile
    from raster_expr import Expr
    from raster_expr.client import Input


Dimension = Literal["y", "x", "band"]
"""A dimension of the array of a GeoTIFF: its rows, its columns or its bands."""

_SOURCE_NUMBERS = itertools.count()
"""The number of each new source, which makes the names of its input and its mask."""


class COGSource(RasterSource["Tile"]):
    """A Cloud-Optimized GeoTIFF, as a source of a [RasterLayer][lonboard.RasterLayer].

    The source reads each tiled GeoTIFF, and it works best with a Cloud-Optimized
    GeoTIFF (COG). A file with no overviews draws slowly when the map is zoomed out,
    because each of its tiles is a full-resolution tile.

    The array of the source has the bands of the GeoTIFF, in the data
    type of the file. A `float64` file is read as `float32`, because the browser has
    no 64-bit float: the source converts each tile, and the nodata value of the file.
    A value that `float32` cannot hold becomes an infinity, and a pixel that is not
    finite is not valid. A pixel with the nodata value of the file is not valid, and
    so is a pixel that the internal mask of the file marks as not valid. An alpha
    band of the file is one band of the array, as each other band is, and it does
    not make a pixel not valid.

    The array of each source has a name of its own, so an expression of two sources
    reads two arrays.

    !!! warning
        Expressions are experimental. This API can change in a later version.

    **Example:**

    ```py
    import raster_expr as rx
    from async_geotiff import GeoTIFF
    from obstore.store import HTTPStore

    from lonboard import Map, RasterLayer
    from lonboard.raster import COGSource

    store = HTTPStore("https://naipeuwest.blob.core.windows.net/naip/v002/co/2023/co_030cm_2023/38104")
    geotiff = await GeoTIFF.open("m_3810401_ne_13_030_20231010_20240104.tif", store=store)

    naip = COGSource(geotiff)
    red, green, blue, nir = naip
    layer = RasterLayer(naip, render=rx.rgb(nir, red, green))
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

        self._geotiff = geotiff
        self._dtype = _storage_type(geotiff.dtype)

        # The nodata value of a `float64` file gets the conversion of its pixels, so
        # that a pixel with the nodata value still equals it. A value that `float32`
        # cannot hold becomes an infinity for both.
        self._nodata = geotiff.nodata
        if self._nodata is not None and geotiff.dtype == np.float64:
            with np.errstate(over="ignore"):
                self._nodata = float(np.float32(self._nodata))

        self._name = f"cog-{next(_SOURCE_NUMBERS)}"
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

        images: list[GeoTIFF | Overview] = [geotiff, *geotiff.overviews]
        levels = [
            AffineLevel(
                transform=image.transform,
                width=image.width,
                height=image.height,
                tile_width=image.tile_width,
                tile_height=image.tile_height,
            )
            for image in images
        ]
        self._has_mask = _has_mask(geotiff)
        self._tileset = AffineTileset(levels, crs=geotiff.crs)

        # The `z` of a tile is the index of its level in the tileset, which has
        # the coarsest level first. So the images have the order of its levels.
        self._images = [images[levels.index(level)] for level in self._tileset.levels]

        transformer = TransformerFromCRS(geotiff.crs, "EPSG:4326", always_xy=True)
        min_x, min_y, max_x, max_y = transformer.transform_bounds(*geotiff.bounds)
        self._bounds = Bbox(min_x, min_y, max_x, max_y)
        self._center = (min_x + (max_x - min_x) / 2, min_y + (max_y - min_y) / 2)

    def to_expr(self) -> Expr:
        """Return this GeoTIFF as a raster-expr expression: the whole array of a tile.

        The expression has each band of the file. To get one band, index or unpack
        the source: `source[3]` is the fourth band, and `red, green, blue, nir =
        source` gives the bands of a file of four.

        Returns:
            The expression, of [raster-expr](https://pypi.org/project/raster-expr/).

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

    def _input(self, name: str) -> Input | None:
        from raster_expr.client import Program

        if name != self._name:
            return None

        # A program gives each array that it reads as an `Input`. One band of the
        # input of this source is a plane, which is a program of its own.
        band = self.to_expr()[0].astype("float32")
        return Program(band).inputs[name]

    async def _fetch_tile(self, x: int, y: int, z: int) -> Tile:
        return await self._images[z].fetch_tile(x, y, boundless=False)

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

    def _tile_arrays(self, tile: Tile) -> TileArrays:
        """Return the array of a tile, in the order of the bytes of the input, and its mask."""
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


def _storage_type(dtype: np.dtype | None) -> StorageType:
    """Return the storage type that a source gives for the data type of a GeoTIFF.

    Raises:
        ValueError: If a source does not read the data type.

    """
    storage_type = None if dtype is None else _storage_type_of(dtype)
    if storage_type is None:
        raise ValueError(
            f"The GeoTIFF has the data type {dtype}, and a source reads only {', '.join(get_args(StorageType))}, and float64 as float32",
        )

    return storage_type

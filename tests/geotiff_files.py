"""GeoTIFF files for the tests of a raster source."""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal

import numpy as np

if TYPE_CHECKING:
    from pathlib import Path

    from numpy.typing import NDArray


def write_geotiff(  # noqa: PLR0913
    path: Path,
    data: NDArray,
    *,
    interleave: Literal["pixel", "band"] = "pixel",
    nodata: float | None = None,
    mask: NDArray[np.bool_] | None = None,
    masked_overviews: bool = True,
) -> Path:
    """Write a tiled GeoTIFF of `data`, whose shape is `(bands, height, width)`.

    The file is in EPSG:4326, with 64-pixel tiles and two overviews. `mask` is `True`
    where a pixel is valid, and the file has it as an internal mask. With
    `masked_overviews=False`, the file gets the mask after its overviews, which then
    have no mask.
    """
    import rasterio
    from rasterio.enums import Resampling
    from rasterio.transform import from_origin

    count, height, width = data.shape
    with (
        rasterio.Env(GDAL_TIFF_INTERNAL_MASK=True),
        rasterio.open(
            path,
            "w",
            driver="GTiff",
            count=count,
            dtype=data.dtype,
            width=width,
            height=height,
            crs="EPSG:4326",
            transform=from_origin(0, 0, 0.01, 0.01),
            nodata=nodata,
            tiled=True,
            blockxsize=64,
            blockysize=64,
            interleave=interleave,
        ) as dst,
    ):
        dst.write(data)
        if mask is not None and masked_overviews:
            dst.write_mask(mask)
        dst.build_overviews([2, 4], Resampling.nearest)
        if mask is not None and not masked_overviews:
            dst.write_mask(mask)

    return path


def gradient(count: int, size: int, dtype: type[np.generic]) -> NDArray:
    """Return `count` bands of `size` by `size` pixels, each with other values.

    Each band, row and column has its own values, so an array whose bytes are in
    another order has other values.
    """
    band, y, x = np.indices((count, size, size))
    return ((band * 80 + y + 2 * x) % 256).astype(dtype)


def pixel_names(size: int) -> NDArray[np.uint8]:
    """Return three bands of `size` by `size` pixels whose values name each pixel.

    The first band is the column of the pixel, the second its row, and the third a
    mix of the two, each modulo 256.
    """
    y, x = np.indices((size, size))
    return np.stack([x % 256, y % 256, (x * 7 + y * 13) % 256]).astype(np.uint8)


def stripes(size: int) -> NDArray[np.bool_]:
    """Return a mask of `size` by `size` pixels that is `False` on diagonal stripes.

    A pixel is not valid where the sum of its row and its column is a multiple of 5.
    """
    y, x = np.indices((size, size))
    return (x + y) % 5 != 0


def masked_quarter() -> tuple[NDArray[np.uint8], NDArray[np.bool_]]:
    """Return the bands and the mask of `cog_uint8_rgb_mask.tif` of geotiff-test-data.

    The three bands of 256 by 256 pixels are 1, and 0 in the top left quarter. The
    mask is `False` in that quarter.
    """
    data = np.ones((3, 256, 256), dtype=np.uint8)
    data[:, :128, :128] = 0
    mask = np.ones((256, 256), dtype=np.bool_)
    mask[:128, :128] = False
    return data, mask

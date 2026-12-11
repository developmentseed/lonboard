"""The sources of a raster layer."""

from ._base import RasterSource
from ._cog import COGSource

__all__ = ["COGSource", "RasterSource"]

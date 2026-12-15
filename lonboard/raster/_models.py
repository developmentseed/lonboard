from __future__ import annotations

import math
from dataclasses import dataclass, field
from itertools import pairwise
from typing import TYPE_CHECKING, Any, Literal, Protocol, runtime_checkable

from pyproj import CRS

if TYPE_CHECKING:
    import sys
    from collections.abc import Sequence

    from affine import Affine
    from morecantile import TileMatrixSet

    if sys.version_info >= (3, 12):
        from collections.abc import Buffer
    else:
        from typing_extensions import Buffer


@dataclass
class EncodedImage:
    """An encoded image in a specific format."""

    # Keep the raw bytes out of the repr; a single tile's repr would otherwise
    # run to megabytes when displayed in a notebook.
    data: Buffer = field(repr=False)
    """Image data as a bytes-like object, such as bytes or memoryview."""

    media_type: Literal["image/png", "image/jpeg", "image/webp", "image/avif"]
    """The media type of the image, indicating its format."""

    def __post_init__(self) -> None:
        if self.media_type not in (
            "image/png",
            "image/jpeg",
            "image/webp",
            "image/avif",
        ):
            raise ValueError(
                f"Invalid media_type {self.media_type!r}. Must be one of 'image/png', 'image/jpeg', 'image/webp', or 'image/avif'.",
            )

        if not isinstance(self.data, (bytes, memoryview)):
            # Check if the input is bytes-like by trying to create a memoryview.
            try:
                memoryview(self.data)
            except TypeError as e:
                raise TypeError(
                    f"data must be a bytes-like object such as bytes or memoryview, not {type(self.data).__name__!r}",
                ) from e

    def _repr_mimebundle_(self, **kwargs: Any) -> dict[str, bytes]:  # noqa: ARG002
        data = self.data if isinstance(self.data, bytes) else bytes(self.data)
        return {self.media_type: data}


@dataclass(frozen=True)
class AffineLevel:
    """One resolution level of a raster grid, from pixel edges to CRS coordinates."""

    transform: Affine
    """Affine transform from pixel `(col, row)` at the array's top-left edge to CRS `(x, y)`."""

    width: int
    """Array width in pixels."""

    height: int
    """Array height in pixels."""

    tile_width: int
    """Tile width in pixels."""

    tile_height: int
    """Tile height in pixels."""

    def __post_init__(self) -> None:
        for name in ("width", "height", "tile_width", "tile_height"):
            value = getattr(self, name)
            if not isinstance(value, int) or value <= 0:
                raise ValueError(f"{name} must be a positive int, got {value!r}")


def _pixel_size(level: AffineLevel) -> float:
    """Return the size of a pixel of `level`, in the units of its CRS.

    This is the geometric mean of the two edges of a pixel, as deck.gl-raster
    measures a level, so it also orders levels whose pixels are not square.
    """
    return math.sqrt(abs(level.transform.a * level.transform.e))


def _northing_is_first(tms: TileMatrixSet, crs: CRS) -> bool:
    """Return whether `pointOfOrigin` of `tms` has its northing or its latitude first.

    This is the rule of morecantile: the `orderedAxes` of the tile matrix set
    where it has them, and the first axis of its CRS otherwise.
    """
    first_axis = tms.orderedAxes[0] if tms.orderedAxes else crs.axis_info[0].abbrev
    return first_axis.upper() in {"Y", "LAT", "N"}


@runtime_checkable
class RasterTileset(Protocol):
    """A tile grid in a source CRS.

    Mirrors deck.gl-raster's `RasterTilesetDescriptor`, with the CRS in place
    of its projection functions.
    """

    @property
    def levels(self) -> Sequence[AffineLevel]:
        """The resolution levels, coarsest first."""
        ...

    @property
    def crs(self) -> CRS:
        """The coordinate reference system of the levels."""
        ...


@dataclass(frozen=True)
class AffineTileset:
    """A tileset whose levels are given as affine transforms.

    Mirrors deck.gl-raster's `AffineTileset`.
    """

    levels: Sequence[AffineLevel]
    """The resolution levels, coarsest first.

    The constructor takes the levels in any order, and sorts them. The index of a
    level in this order is the `z` of a tile.
    """

    crs: CRS
    """The coordinate reference system of the levels."""

    def __post_init__(self) -> None:
        if len(self.levels) == 0:
            raise ValueError("AffineTileset needs at least one level")

        levels = sorted(self.levels, key=_pixel_size, reverse=True)
        for coarser, finer in pairwise(levels):
            if _pixel_size(coarser) == _pixel_size(finer):
                raise ValueError(
                    "AffineTileset needs levels of different pixel sizes to order "
                    f"them, and two levels have the pixel size {_pixel_size(finer)}",
                )

        object.__setattr__(self, "levels", tuple(levels))
        if not isinstance(self.crs, CRS):
            object.__setattr__(self, "crs", CRS.from_user_input(self.crs))

    @classmethod
    def from_tms(cls, tms: TileMatrixSet) -> AffineTileset:
        """Create a tileset from a morecantile `TileMatrixSet`, with one level per tile matrix.

        Args:
            tms: The tile matrix set.

        Raises:
            ValueError: If a tile matrix has `variableMatrixWidths`, which an
                affine level cannot describe.

        Returns:
            A new AffineTileset instance.

        """
        from affine import Affine

        crs = CRS.from_user_input(tms.crs.root)
        northing_first = _northing_is_first(tms, crs)
        levels = []
        for matrix in tms.tileMatrices:
            if matrix.variableMatrixWidths:
                raise ValueError(
                    f"Tile matrix {matrix.id!r} has variableMatrixWidths, which an "
                    "affine level cannot describe",
                )

            # `pointOfOrigin` is in the axis order of the CRS.
            first, second = matrix.pointOfOrigin
            x0, y0 = (second, first) if northing_first else (first, second)
            sign = 1.0 if matrix.cornerOfOrigin == "bottomLeft" else -1.0
            levels.append(
                AffineLevel(
                    transform=Affine(
                        matrix.cellSize,
                        0.0,
                        x0,
                        0.0,
                        sign * matrix.cellSize,
                        y0,
                    ),
                    width=matrix.matrixWidth * matrix.tileWidth,
                    height=matrix.matrixHeight * matrix.tileHeight,
                    tile_width=matrix.tileWidth,
                    tile_height=matrix.tileHeight,
                ),
            )

        return cls(levels, crs=crs)

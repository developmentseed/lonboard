"""What a raster layer draws, as the trait of `render` parses it."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Callable

    from raster_expr.client import Program

    from lonboard.raster._models import EncodedImage
    from lonboard.raster._source import RasterSource


@dataclass(frozen=True)
class Expression:
    """What a layer of a source draws: a color of raster-expr, parsed."""

    source: RasterSource
    """The source of the layer, which gives the arrays of each tile."""

    program: Program
    """The program of the color, which gives the slot of each parameter."""

    shader: str
    """The JSON text of the shader of the program, which the browser runs."""


@dataclass(frozen=True)
class Callback:
    """What a layer of a callback draws: the images that a callback renders."""

    render_tile: Callable[[Any], EncodedImage | None]
    """The callback, with a check that it returns an `EncodedImage` or `None`."""

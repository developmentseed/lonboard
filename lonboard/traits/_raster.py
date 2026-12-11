# ruff: noqa: SLF001

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from pyproj import CRS
from traitlets import TraitError

from lonboard.traits._base import FixedErrorTraitType

if TYPE_CHECKING:
    from collections.abc import Callable

    from morecantile import TileMatrixSet
    from raster_expr.client import Program
    from traitlets.traitlets import HasTraits, TraitType

    from lonboard.layer import RasterLayer
    from lonboard.raster import EncodedImage, RasterSource


def serialize_crs(crs: CRS, _obj: Any) -> dict:
    """Serialize a pyproj CRS object to a dict."""
    return crs.to_json_dict()


class ProjectionTrait(FixedErrorTraitType):
    """Validation for Projection.

    This allows as input:

    - a pyproj CRS object
    - a rasterio CRS object
    - any input that pyproj.CRS.from_user_input can parse (e.g. "EPSG:4326")

    Internally, it gets serialized as PROJJSON to send to JS.
    """

    def __init__(
        self: TraitType,
        *args: Any,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)

        self.tag(sync=True, to_json=serialize_crs)

    def validate(self, obj: HasTraits | None, value: Any) -> Any:
        if isinstance(value, CRS):
            return value

        if value.__class__.__module__.startswith("rasterio"):
            return CRS(value)

        try:
            return CRS.from_user_input(value)
        except:  # noqa: E722
            self.error(obj, value, info="to be a valid CRS input (e.g. EPSG:4326)")


def serialize_tile_matrix_set(tms: TileMatrixSet | None, _obj: Any) -> dict | None:
    """Serialize a TileMatrixSet object to a dict."""
    if tms is None:
        return None

    return tms.model_dump(mode="json", exclude_none=True)


class TileMatrixSetTrait(FixedErrorTraitType):
    """Validation for TileMatrixSet.

    This allows as input:

    - a morecantile [TileMatrixSet][morecantile.models.TileMatrixSet] object
    - Python `dict` representing a TileMatrixSet.
    """

    def __init__(
        self: TraitType,
        *args: Any,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)

        self.tag(sync=True, to_json=serialize_tile_matrix_set)

    def validate(self, obj: HasTraits | None, value: Any) -> Any:
        from morecantile.models import TileMatrixSet

        if isinstance(value, TileMatrixSet):
            return value

        try:
            return TileMatrixSet(**value)
        except:  # noqa: E722
            self.error(obj, value, info="to be a valid TileMatrixSet dict")


@dataclass(frozen=True)
class Expression:
    """What a layer of a source draws: a color of raster-expr, parsed."""

    source: RasterSource[Any]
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


class RasterRenderTrait(FixedErrorTraitType):
    """Validation for the `render` of a RasterLayer: what the layer draws.

    This allows as input:

    - For a layer of a source, a color of `rx.rgb` or `rx.rgba` of raster-expr that
      reads only the arrays of the source.
    - For a layer of `from_geotiff` or `from_pmtiles`, a callback that renders a tile.

    The trait parses each value one time, with the layer, and keeps the result on the
    layer as `_drawing`. The observer of `render` sends it to the browser. traitlets
    keeps the value that `validate` returns, and `layer.render` returns that value, so
    `validate` returns the value as it is.
    """

    def validate(self, obj: RasterLayer, value: Any) -> Any:
        match obj._source:
            # A layer of `from_geotiff` or `from_pmtiles` draws the images of a callback.
            case None:
                drawing = self._parse_callback(obj, value)
            # A layer of a source draws an expression of the arrays of the source.
            case source:
                drawing = self._parse_color(obj, source, value)

        obj._drawing = drawing
        return value

    def _parse_color(
        self,
        obj: RasterLayer,
        source: RasterSource[Any],
        value: Any,
    ) -> Expression:
        """Parse a color into its program and its shader."""
        from raster_expr import Color
        from raster_expr.client import Program

        if not isinstance(value, Color):
            self.error(obj, value, info="a color of rx.rgb or rx.rgba")

        # raster-expr refuses a color that it cannot compile, and the source refuses an
        # array that it does not give. Each error names its cause.
        try:
            program = Program(value)
            source._check_program(program)
            shader = program.compile().to_json()
        except (TypeError, ValueError) as error:
            raise TraitError(str(error)) from error

        return Expression(source=source, program=program, shader=shader)

    def _parse_callback(self, obj: RasterLayer, value: Any) -> Callback:
        """Parse a callback that renders a tile."""
        if not callable(value):
            self.error(
                obj,
                value,
                info="a callback that renders a tile, because this layer draws the images of a callback (a color draws with RasterLayer(COGSource(geotiff), render=...))",
            )

        return Callback(render_tile=_checked(value))


def _checked(
    render_tile: Callable[[Any], Any],
) -> Callable[[Any], EncodedImage | None]:
    """Return `render_tile` with a check that it returns an `EncodedImage` or `None`."""
    from lonboard.raster import EncodedImage

    def checked(tile: Any) -> EncodedImage | None:
        """Render a tile with `render_tile`, and refuse an output of another type."""
        output = render_tile(tile)
        if output is not None and not isinstance(output, EncodedImage):
            raise TypeError(
                f"render must return an EncodedImage or None, not {type(output).__name__!r}",
            )

        return output

    return checked

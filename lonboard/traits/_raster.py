# ruff: noqa: SLF001

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pyproj import CRS
from traitlets import TraitError

from lonboard.traits._base import FixedErrorTraitType

if TYPE_CHECKING:
    from collections.abc import Callable

    from traitlets.traitlets import HasTraits, TraitType

    from lonboard.layer import RasterLayer
    from lonboard.raster import EncodedImage, RasterSource, RasterTileset
    from lonboard.raster._drawing import Callback, Expression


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


def meters_per_unit(crs: CRS) -> float:
    """Meters per horizontal CRS unit, as a TileMatrixSet's `metersPerUnit`."""
    # pyproj gives the size of the unit of an axis: in meters for a length, and
    # in radians for an angle. So the name of the unit is not read, which a CRS
    # from WKT can write in more than one way.
    factor = crs.axis_info[0].unit_conversion_factor
    if crs.is_geographic:
        # One radian along the equator is the semi-major axis of the ellipsoid.
        return factor * crs.ellipsoid.semi_major_metre

    return factor


def serialize_tileset(tileset: RasterTileset | None, _obj: Any) -> list[dict] | None:
    """Serialize a tileset's levels as deck.gl-raster `AffineTilesetLevelOptions`."""
    if tileset is None:
        return None

    mpu = meters_per_unit(tileset.crs)
    return [
        {
            "affine": [float(v) for v in tuple(level.transform)[:6]],
            "arrayWidth": level.width,
            "arrayHeight": level.height,
            "tileWidth": level.tile_width,
            "tileHeight": level.tile_height,
            "mpu": mpu,
        }
        for level in tileset.levels
    ]


class RasterTilesetTrait(FixedErrorTraitType):
    """Validation for a raster tile grid.

    This allows as input any [RasterTileset][lonboard.raster.RasterTileset] with at
    least one level, such as an [AffineTileset][lonboard.raster.AffineTileset].
    """

    def __init__(
        self: TraitType,
        *args: Any,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)

        self.tag(sync=True, to_json=serialize_tileset)

    def validate(self, obj: HasTraits | None, value: Any) -> Any:
        # `lonboard.raster` imports `lonboard.traits`, so this module imports from
        # it at the call, and not at the top.
        from lonboard.raster import AffineLevel, RasterTileset

        if (
            isinstance(value, RasterTileset)
            and len(value.levels) > 0
            and all(isinstance(level, AffineLevel) for level in value.levels)
        ):
            return value

        return self.error(
            obj,
            value,
            info="to be a RasterTileset with AffineLevel levels",
        )


class RasterRenderTrait(FixedErrorTraitType):
    """Validation for the `render` of a RasterLayer: what the layer draws.

    This allows as input:

    - For a layer of a source, a color of `rx.rgb` or `rx.rgba` of raster-expr that
      reads only the arrays of the source, or a callback that renders a tile.
    - For a layer of `from_geotiff` or `from_pmtiles`, a callback that renders a tile.

    The trait parses each value one time, with the layer, and keeps the result on the
    layer as `_drawing`. The observer of `render` sends it to the browser. traitlets
    keeps the value that `validate` returns, and `layer.render` returns that value, so
    `validate` returns the value as it is.
    """

    def validate(self, obj: RasterLayer, value: Any) -> Any:
        match obj._source:
            # A layer of `from_geotiff` or `from_pmtiles` draws the images of a
            # callback.
            case None:
                drawing = self._parse_callback(obj, value)
            # A layer of a source draws the images of a callback, or an expression of
            # the arrays of the source. A color of raster-expr is not callable.
            case _ if callable(value):
                drawing = self._parse_callback(obj, value)
            case source:
                drawing = self._parse_color(obj, source, value)

        obj._drawing = drawing
        return value

    def _parse_color(
        self,
        obj: RasterLayer,
        source: RasterSource,
        value: Any,
    ) -> Expression:
        """Parse a color into its program and its shader."""
        # `lonboard.raster` imports `lonboard.traits`, so this module imports from
        # it at the call, and not at the top.
        from lonboard.raster._drawing import Expression
        from lonboard.raster._source import _require_raster_expr

        _require_raster_expr()
        from raster_expr import Color
        from raster_expr.client import Program

        if not isinstance(value, Color):
            self.error(
                obj,
                value,
                info="a color of rx.rgb or rx.rgba, or a callback that renders a tile",
            )

        # raster-expr refuses a color that it cannot compile, and the source refuses an
        # array that it does not give. Each error names its cause.
        try:
            program = Program(value)
            source._check_program(program)
            shader = program.compile()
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

        from lonboard.raster._drawing import Callback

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

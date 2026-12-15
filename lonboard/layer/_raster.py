# ruff: noqa: SLF001, ERA001

from __future__ import annotations

import asyncio
import traceback
from contextlib import redirect_stderr, redirect_stdout
from importlib.metadata import version
from typing import (
    TYPE_CHECKING,
    Any,
    Generic,
    Literal,
    Protocol,
    TypeVar,
    Unpack,
)

import ipywidgets
import numpy as np
from pyproj.transformer import Transformer
from traitlets.traitlets import Dict, Instance, Int, observe

import lonboard.traits as t
from lonboard._geoarrow.ops import Bbox, WeightedCentroid
from lonboard._version import __version__
from lonboard.layer._base import BaseLayer
from lonboard.raster import (
    AffineLevel,
    AffineTileset,
    EncodedImage,
    ParameterWidget,
    RasterSource,
    RasterTileset,
)
from lonboard.raster._drawing import Callback, Expression
from lonboard.raster._source import TileArrays
from lonboard.traits import ProjectionTrait, RasterRenderTrait, RasterTilesetTrait

if TYPE_CHECKING:
    import sys
    from collections.abc import Iterable

    import xarray as xr
    from affine import Affine
    from async_geotiff import GeoTIFF, Overview, Tile
    from async_pmtiles import PMTilesReader
    from numpy.typing import NDArray
    from pyproj import CRS
    from raster_expr import Color, Parameter
    from raster_expr.client import Program

    from lonboard.types.layer import RasterLayerKwargs

    if sys.version_info >= (3, 12):
        from collections.abc import Buffer
    else:
        from typing_extensions import Buffer


# These must be kept in sync with src/model/layer/raster/index.ts
MSG_KIND = "raster-get-tile-data"
MSG_KIND_CANCEL = f"{MSG_KIND}-cancel"
MSG_KIND_ERROR = "raster-error"

Tile_co = TypeVar("Tile_co", covariant=True)
"""Covariant generic type for type that FetchTile can return."""

Tile_contra = TypeVar("Tile_contra", contravariant=True)
"""Contravariant generic type for type that RenderTile can receive."""

T = TypeVar("T")


class FetchTile(Protocol[Tile_co]):
    """Protocol for user-defined fetch_tile function."""

    async def __call__(self, x: int, y: int, z: int) -> Tile_co:
        """Fetch a tile asynchronously.

        Args:
            x: The x coordinate of the tile.
            y: The y coordinate of the tile.
            z: The zoom level of the tile.

        Returns:
            A Tile object representing the fetched tile.

        """
        ...


class RenderTile(Protocol[Tile_contra]):
    """Protocol for the user-defined `render` callback of a layer."""

    def __call__(self, tile: Tile_contra) -> EncodedImage | None:
        """Render a tile.

        Args:
            tile: A tile object returned by FetchTile.

        Returns:
            An RGBA numpy array representing the rendered tile.

        """
        ...


def handle_anywidget_dispatch(
    widget: RasterLayer,
    msg: str | list | dict,
    buffers: list[bytes],
) -> None:
    if not isinstance(msg, dict):
        return

    kind = msg.get("kind")

    if kind == MSG_KIND_CANCEL:
        task_id = msg.get("id")
        if not isinstance(task_id, str):
            return
        task = widget._pending_tasks.pop(task_id, None)
        if task is not None:
            task.cancel()
        return

    # An error of the browser, such as a page with no WebGPU, which the map shows.
    if kind == MSG_KIND_ERROR:
        message = msg.get("message")
        if isinstance(message, str):
            # For an error that is a bug, the browser sends what a bug report needs
            # from it, and the versions of the Python packages go before that.
            report = msg.get("report")
            if isinstance(report, str):
                message = f"{message}\n\n{_versions()}\n{report}"

            widget._error_output.append_stderr(message)
        return

    if kind != MSG_KIND:
        return

    # Schedule the async handler on the event loop
    task_id = msg["id"]
    task = asyncio.create_task(_handle_tile_request(widget, msg, buffers))
    widget._pending_tasks[task_id] = task
    task.add_done_callback(lambda _: widget._pending_tasks.pop(task_id, None))


async def _handle_tile_request(
    widget: RasterLayer,
    msg: dict,
    buffers: list[bytes],  # noqa: ARG001
) -> None:
    """Async handler for tile data requests from the frontend."""
    output = widget._error_output
    content = msg.get("msg", {})
    tile = content.get("tile", {})
    index = tile.get("index", {})
    x = index.get("x")
    y = index.get("y")
    z = index.get("z")

    try:
        if widget.debug:
            output.append_stdout(f"Received tile request: {msg}")

        if widget.debug:
            output.append_stdout(f"Fetching tile at x={x}, y={y}, z={z}\n")

        loaded_tile = await widget._fetch_tile(x=x, y=y, z=z)

        # TODO: put rendering in thread pool?
        with (
            redirect_stdout(output.open_stdout()),  # type: ignore
            redirect_stderr(output.open_stderr()),  # type: ignore
        ):
            rendered = widget._render_tile(loaded_tile)
        if isinstance(rendered, TileArrays):
            _send_tile_arrays(widget, msg["id"], rendered)
            return

        if rendered is None:
            widget.send(
                {
                    "id": msg["id"],
                    "kind": f"{MSG_KIND}-response",
                    "response": {
                        "type": "empty",
                    },
                },
            )
            return

        response_buffers = [rendered.data]

        widget.send(
            {
                "id": msg["id"],
                "kind": f"{MSG_KIND}-response",
                "response": {
                    "type": "encoded-image",
                    "media_type": rendered.media_type,
                },
            },
            response_buffers,
        )
    except Exception:  # noqa: BLE001
        error_msg = traceback.format_exc()
        output.append_stderr(
            f"Error handling tile request for input {tile}\n: {error_msg}\n",
        )

        widget.send(
            {
                "id": msg["id"],
                "kind": f"{MSG_KIND}-response",
                "response": {"error": error_msg},
            },
        )


def _send_tile_arrays(widget: RasterLayer, msg_id: str, tile: TileArrays) -> None:
    """Send the arrays of a tile, as the `arrays` variant of the reply.

    The buffers are views of the bytes of the arrays, in the order of `arrays`, and
    then of the bytes of the masks, in the order of `masks`.
    """
    widget.send(
        {
            "id": msg_id,
            "kind": f"{MSG_KIND}-response",
            "response": {
                "type": "arrays",
                "width": tile.width,
                "height": tile.height,
                "arrays": [
                    {
                        "name": array.name,
                        "dtype": array.data.dtype.name,
                        "axes": list(array.axes),
                    }
                    for array in tile.arrays
                ],
                "masks": [{"name": mask.name} for mask in tile.masks],
            },
        },
        [
            *(_bytes_of(array.data) for array in tile.arrays),
            *(_bytes_of(mask.data) for mask in tile.masks),
        ],
    )


def _versions() -> str:
    """Return the versions of Lonboard and of raster-expr, as one line of a bug report."""
    return f"Versions: lonboard {__version__}, raster-expr {version('raster-expr')}"


def _bytes_of(array: NDArray[Any]) -> NDArray[np.uint8]:
    """Return the bytes of a C-contiguous array as a flat array, with no copy."""
    # Jupyter measures a buffer with `len()`, which is the count of bytes only for a
    # flat array of bytes. With that count, it sends a large buffer with no copy.
    return np.frombuffer(array, dtype=np.uint8)


def _widgets_by_slot(
    program: Program,
    widgets: Iterable[ParameterWidget],
) -> dict[int, ParameterWidget]:
    """Return each widget whose parameter `program` uses, by its slot in `program`.

    A widget of a parameter that `program` does not use is not in the result, so it
    has no effect.
    """
    slots = {}
    for widget in widgets:
        slot = _slot_of(program, widget._parameter)
        if slot is not None:
            slots[slot] = widget

    return slots


def _slot_of(program: Program, parameter: Parameter) -> int | None:
    """Return the slot of a parameter in a program, or `None` if it does not use it."""
    try:
        return program.slot_of(parameter)
    except ValueError:
        return None


class RasterLayer(BaseLayer, Generic[T]):
    """The RasterLayer renders raster imagery.

    This layer expects input such as Cloud-Optimized GeoTIFFs (COGs) that can be
    efficiently accessed by internal tiles.

    The layer draws the images of a `render` callback, which Python renders for each
    tile, or an expression of a [source][lonboard.raster.RasterSource], which the
    browser runs on the GPU for each tile.
    """

    # Prevent garbage collection of async tasks before they complete.
    # Tasks are keyed by their UUID so they can be cancelled by ID when JS
    # fires an AbortSignal. Entries are removed automatically on completion.
    _pending_tasks: dict[str, asyncio.Task[None]]

    _fetch_tile: FetchTile[T]
    _bounds: Bbox | None
    _center: tuple[float, float] | None

    _source: RasterSource[T] | None
    """The source of the layer, which `render` parses a color with.

    `None` for a layer of `from_geotiff`, `from_pmtiles` or `from_xarray`, which draws
    the images of a callback.
    """

    _drawing: Expression | Callback
    """What the layer draws: the parse of `render`, which the trait makes."""

    def __init__(
        self,
        source: RasterSource[T],
        /,
        *,
        render: Color | RenderTile[T],
        **kwargs: Unpack[RasterLayerKwargs],
    ) -> None:
        """Create a RasterLayer that draws a source.

        `render` draws each tile of the source in one of two ways:

        - A color of [raster-expr](https://pypi.org/project/raster-expr/). Python
          compiles the expression to a shader, and the browser runs the shader on
          the GPU for each tile, with
          [WebGPU](https://developer.mozilla.org/en-US/docs/Web/API/WebGPU_API). The
          tiles of the source go to the browser as they are, and the browser draws
          the colors of the shader. The page of the map needs a browser with WebGPU,
          on HTTPS or on `localhost`.
        - A callback, which renders each tile in Python as an
          [EncodedImage][lonboard.raster.EncodedImage]. The browser draws the image.
          This needs neither raster-expr nor WebGPU.

        !!! warning
            Expressions are experimental. This API can change in a later version.

        **Example:**

        ```py
        import raster_expr as rx
        from async_geotiff import GeoTIFF

        from lonboard import Map, RasterLayer
        from lonboard.raster import COGSource

        geotiff = await GeoTIFF.open(path, store=store)
        naip = COGSource(geotiff)
        red, green, blue, nir = naip
        layer = RasterLayer(naip, render=rx.rgb(nir, red, green))
        m = Map(layer)
        ```

        Args:
            source: The data of the layer, such as a
                [COGSource][lonboard.raster.COGSource].

        Keyword Args:
            render: The color of each pixel, or a callback that renders a tile.

                A color is an expression of the bands of `source` that ends in
                `rx.rgb` or `rx.rgba` of raster-expr.

                A callback takes a tile of `source`, such as a
                [Tile][async_geotiff.Tile] of a `COGSource`, and returns an
                [EncodedImage][lonboard.raster.EncodedImage], or `None` for a tile
                with nothing to draw.

                Set [`render`][lonboard.RasterLayer.render] later to draw another
                color, or another callback.
            kwargs: Other attributes of the layer, such as `opacity`.

        Raises:
            TypeError: If `source` is not a source, such as a `GeoTIFF` in place of a
                `COGSource`.
            TraitError: If `render` is neither a color of `rx.rgb` or `rx.rgba` nor a
                callback, or if a color reads an array that `source` does not give,
                such as the input of another source.
            ImportError: If `render` is not a callback and raster-expr is not
                installed.

        """
        if not isinstance(source, RasterSource):
            raise TypeError(
                f"RasterLayer takes a source, such as COGSource(geotiff), and not {type(source).__name__!r}",
            )

        # The trait `render` parses the color with the source, so the error of an
        # expression that does not fit its source comes at this line, before the
        # browser gets the shader.
        self._source = source
        self._init_tiles(
            fetch_tile=source._fetch_tile,
            bounds=source._bounds,
            center=source._center,
        )
        super().__init__(
            _tileset=source._tileset,
            _crs=source._tileset.crs,
            render=render,
            **kwargs,
        )  # type: ignore

    # A staticmethod, as `from_pmtiles` and `from_geotiff` are: see the note there.
    @staticmethod
    def _from_tiles(
        *,
        _tileset: RasterTileset | None,
        _fetch_tile: FetchTile[T],
        _render_tile: RenderTile[T],
        _bounds: Bbox | None = None,
        _center: tuple[float, float] | None = None,
        _crs: CRS | None = None,
        **kwargs: Unpack[RasterLayerKwargs],
    ) -> RasterLayer[T]:
        """Make a layer that draws the images of a `render` callback.

        `from_geotiff`, `from_pmtiles` and `from_xarray` make their layer with this
        function.
        """
        # A value that is not a tileset is left for the trait to reject.
        if isinstance(_tileset, RasterTileset):
            _crs = _tileset.crs
        elif _tileset is None and _crs is None:
            raise ValueError("Without a _tileset, _crs is required")

        # `__init__` takes a source. So this function makes the instance with
        # `__new__`, and then runs the `__init__` of the base class.
        layer = RasterLayer.__new__(RasterLayer)
        layer._source = None
        layer._init_tiles(fetch_tile=_fetch_tile, bounds=_bounds, center=_center)
        super(RasterLayer, layer).__init__(
            _tileset=_tileset,
            _crs=_crs,
            render=_render_tile,
            **kwargs,
        )  # type: ignore

        return layer

    def _init_tiles(
        self,
        *,
        fetch_tile: FetchTile[T],
        bounds: Bbox | None,
        center: tuple[float, float] | None,
    ) -> None:
        """Set how the layer fetches a tile that the browser asks for."""
        self._pending_tasks = {}
        self._fetch_tile = fetch_tile
        self.on_msg(handle_anywidget_dispatch)
        self._bounds = bounds
        self._center = center

    def _render_tile(self, tile: T) -> EncodedImage | TileArrays | None:
        """Return what the browser draws a tile with."""
        match self._drawing:
            # An expression: the arrays of the tile, which the browser runs it on.
            case Expression(source=source):
                return source._tile_arrays(tile)
            # A callback: the image that it renders.
            case Callback(render_tile=render_tile):
                return render_tile(tile)

    @observe("render")
    def _send_drawing(self, _change: dict[str, Any]) -> None:
        """Send the new drawing to the browser in one message.

        For an expression, the browser runs the new shader on the tiles that it
        has. For a callback, it asks for each tile in view again.
        """
        with self.hold_sync():
            match self._drawing:
                # An expression: its shader, and the slot of each widget in it.
                case Expression(program=program, shader=shader):
                    self._shader = shader.to_json()
                    self._parameters = _widgets_by_slot(
                        program,
                        self._parameters.values(),
                    )
                # A callback: no shader, and Python renders each new tile with it.
                # The widgets stay, for a later expression of their parameters.
                case Callback():
                    self._shader = None

            self._render_version += 1

    def parameter(self, parameter: Parameter, /) -> ParameterWidget:
        """Return the widget of a parameter of the expression of this layer.

        The widget holds the value of the parameter, which the layer draws with. Link
        a slider to its `value` with
        [jsdlink][ipywidgets.widgets.widget_link.jsdlink], and the browser draws the
        tiles again at each step of the slider. A step needs no new tile and no work
        in Python. Python can set the value too.

        One slider can move a parameter in two layers: link it to the widget of the
        parameter of each layer.

        A new value of [`render`][lonboard.RasterLayer.render] keeps the widget of
        each parameter that the new expression uses, with its value and its links.
        The widget of a parameter that the new expression does not use has no effect
        any more.

        !!! warning
            Expressions are experimental. This API can change in a later version.

        **Example:**

        ```py
        import raster_expr as rx
        from ipywidgets import FloatSlider, jsdlink

        threshold = rx.param(100.0)
        red, green, blue, nir = naip
        layer = RasterLayer(naip, render=rx.rgb(rx.where(nir > threshold, nir, 0), red, green))

        slider = FloatSlider(value=100.0, min=0.0, max=255.0)
        jsdlink((slider, "value"), (layer.parameter(threshold), "value"))
        # The same slider moves the threshold of a second layer too.
        jsdlink((slider, "value"), (other_layer.parameter(threshold), "value"))
        slider
        ```

        Args:
            parameter: A parameter of the expression of this layer, from `rx.param`.

        Returns:
            The widget of the parameter. Each call with one parameter returns the same
            widget.

        Raises:
            TypeError: If `parameter` is not a parameter of raster-expr.
            ValueError: If the expression of this layer does not use `parameter`, or
                if this layer draws the images of a `render` callback.

        """
        match self._drawing:
            # A callback has no parameter.
            case Callback():
                raise ValueError(
                    "This layer draws the images of a render callback, which has no parameter",
                )
            # An expression: the widget of the slot of the parameter in its program.
            case Expression(program=program):
                slot = program.slot_of(parameter)
                widget = self._parameters.get(slot)
                if widget is None:
                    widget = ParameterWidget(parameter)
                    self._parameters = {**self._parameters, slot: widget}

                return widget

    @property
    def _bbox(self) -> Bbox:
        # TODO: compute bounds from TMS if not explicitly set
        assert self._bounds is not None
        return self._bounds

    @property
    def _weighted_centroid(self) -> WeightedCentroid:
        assert self._center is not None
        return WeightedCentroid(x=self._center[0], y=self._center[1], num_items=100)

    # Note: this is a staticmethod because it always returns a concrete instance of
    # RasterLayer[Tile]
    # The typing doesn't work out if this is `@classmethod` because the type checker
    # tries and fails to associate `T` with `Tile`.
    @staticmethod
    def from_pmtiles(
        reader: PMTilesReader,
        **kwargs: Unpack[RasterLayerKwargs],
    ) -> RasterLayer[Buffer | None]:
        """Create a RasterLayer from a PMTiles archive.

        **Example:**

        Using [`obstore.store.HTTPStore`][obstore.store.HTTPStore] to read a PMTiles
        file over HTTP:

        ```py
        from async_pmtiles import PMTilesReader
        from lonboard import Map, RasterLayer
        from obstore.store import HTTPStore

        store = HTTPStore("https://air.mtn.tw")
        reader = await PMTilesReader.open("flowers.pmtiles", store=store)
        layer = RasterLayer.from_pmtiles(reader)
        m = Map(layer)
        ```

        Args:
            reader: A PMTilesReader instance from [`async-pmtiles`](https://github.com/developmentseed/async-pmtiles). Refer to the `async-pmtiles` documentation for how to create a PMTilesReader from various input sources.

        Keyword Args:
            kwargs: parameters passed on to `__init__`

        Raises:
            ValueError: if the PMTiles tile type is not a supported raster format (i.e.
                PNG, JPEG, WEBP, or AVIF).

        Returns:
            A new RasterLayer instance.

        """
        from pmtiles.tile import TileType

        media_type: Literal["image/png", "image/jpeg", "image/webp", "image/avif"]
        match reader.tile_type:
            case TileType.PNG:
                media_type = "image/png"
            case TileType.JPEG:
                media_type = "image/jpeg"
            case TileType.WEBP:
                media_type = "image/webp"
            case TileType.AVIF:
                media_type = "image/avif"
            case _:
                raise ValueError(
                    f"PMTiles tile type {reader.tile_type} is not supported by RasterLayer. "
                    "Only raster tile types are supported.",
                )

        async def fetch_tile(
            x: int,
            y: int,
            z: int,
        ) -> Buffer | None:
            """Fetch a specific tile from the PMTiles archive."""
            buffer = await reader.get_tile(x=x, y=y, z=z)
            if buffer is None:
                return None

            return buffer

        def render_tile(tile: Buffer | None) -> EncodedImage | None:
            """Return a tile of the archive as an image of its media type."""
            if tile is None:
                return None

            return EncodedImage(data=tile, media_type=media_type)

        # Remove the kwargs that we override
        kwargs.pop("min_zoom", None)
        kwargs.pop("max_zoom", None)
        kwargs.pop("extent", None)

        return RasterLayer._from_tiles(
            # PMTiles archives use standard Web Mercator XYZ tiles, which the
            # frontend renders when there's no tileset.
            _tileset=None,
            _crs="EPSG:3857",
            _fetch_tile=fetch_tile,
            _render_tile=render_tile,
            min_zoom=reader.minzoom,
            max_zoom=reader.maxzoom,
            extent=reader.bounds,
            _bounds=Bbox(*reader.bounds),
            _center=reader.center[:2],
            **kwargs,  # type: ignore
        )

    # Note: this is a staticmethod because it always returns a concrete instance of
    # RasterLayer[Tile]
    # The typing doesn't work out if this is `@classmethod` because the type checker
    # tries and fails to associate `T` with `Tile`.
    @staticmethod
    def from_geotiff(
        geotiff: GeoTIFF,
        /,
        *,
        render: RenderTile[Tile],
        **kwargs: Unpack[RasterLayerKwargs],
    ) -> RasterLayer[Tile]:
        """Create a RasterLayer from a GeoTIFF instance from [Async-GeoTIFF].

        This supports visualizing _virtually any_ [GeoTIFF][async_geotiff.GeoTIFF] instance, no matter whether it's a local file or stored on a remote store like S3.

        This works best with [Cloud-Optimized GeoTIFFs](https://cogeo.org/) (COGs) since they are designed for efficient access by internal tiles. But it will work with any tiled GeoTIFF.

        [Async-GeoTIFF]: https://developmentseed.org/async-geotiff/latest/

        Args:
            geotiff: A GeoTIFF instance from [Async-GeoTIFF]. Refer to the [Async-GeoTIFF] documentation for how to create a GeoTIFF from various input sources.

        Keyword Args:
            render: A callback to transform a [Tile][async_geotiff.Tile] into a PNG-formatted image. The callback must return an [EncodedImage][lonboard.raster.EncodedImage] instance.

                Keep in mind that an [`async_geotiff.RasterArray`][async_geotiff.RasterArray] stores pixel data in "band-major" order, meaning that the shape is (bands, height, width). You'll usually need to transpose the array to (height, width, bands) before converting to PNG. You can use the [async_geotiff.utils.reshape_as_image][async_geotiff.utils.reshape_as_image] utility function to do this.

                Also keep in mind that the tile data is not necessarily in visual RGBA format, so you may need to do some processing in `render` to convert it to RGBA. For example, you might need to apply a color map to a single-band raster, or handle alpha compositing if the GeoTIFF has an alpha channel.
            kwargs: parameters passed on to `__init__`

        Raises:
            TraitError: If `render` is not a callback, such as a color of
                raster-expr, which draws with `RasterLayer(COGSource(geotiff),
                render=...)`.

        Returns:
            A new RasterLayer instance.

        """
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
        tileset = AffineTileset(levels, crs=geotiff.crs)

        # The `z` of a tile is the index of its level in the tileset, which has
        # the coarsest level first. So the images have the order of its levels.
        images = [images[levels.index(level)] for level in tileset.levels]

        async def geotiff_fetch_tile(
            x: int,
            y: int,
            z: int,
        ) -> Tile:
            """Fetch a specific tile from the GeoTIFF."""
            return await images[z].fetch_tile(x, y, boundless=False)

        transformer = Transformer.from_crs(geotiff.crs, "EPSG:4326", always_xy=True)
        wgs84_bounds = transformer.transform_bounds(*geotiff.bounds)
        wgs84_center = (
            wgs84_bounds[0] + (wgs84_bounds[2] - wgs84_bounds[0]) / 2,
            wgs84_bounds[1] + (wgs84_bounds[3] - wgs84_bounds[1]) / 2,
        )

        return RasterLayer._from_tiles(
            _tileset=tileset,
            _fetch_tile=geotiff_fetch_tile,
            _render_tile=render,
            _bounds=Bbox(*wgs84_bounds),
            _center=wgs84_center,
            **kwargs,
        )

    @staticmethod
    def from_xarray(  # noqa: PLR0913
        data: xr.DataArray,
        /,
        *,
        render: RenderTile[xr.DataArray],
        variable: str | None = None,
        crs: CRS | str | int | None = None,
        transform: Affine | None = None,
        tile_size: int | None = None,
        **kwargs: Unpack[RasterLayerKwargs],
    ) -> RasterLayer[xr.DataArray]:
        """Create a RasterLayer from an [xarray][xarray.DataArray] `DataArray`.

        Each tile is read from the array in Python as the browser asks for it,
        so the array may be in memory, dask-backed, or lazily opened from a
        store such as Zarr.

        **Example:**

        ```py
        import xarray as xr
        from lonboard import Map, RasterLayer

        da = xr.open_zarr("s3://bucket/data.zarr")["temperature"].isel(time=0)
        layer = RasterLayer.from_xarray(da, render=render)
        m = Map(layer)
        ```

        Args:
            data: A `DataArray` with dims `(y, x)` or `(band, y, x)`. The last two dims are the spatial dims; select any others away with `.isel()` or `.sel()` first. The spatial coordinates must be 1-D and evenly spaced, unless `transform` is given.

        Keyword Args:
            render: A callback that turns one loaded tile into an [EncodedImage][lonboard.raster.EncodedImage], or returns `None` for an empty tile. It receives a `DataArray` window of `data`, with its coordinates, of shape `(y, x)` or `(band, y, x)`; edge tiles are smaller than the tile size. Missing values are whatever xarray decoded, usually `NaN`; make them transparent in the image you return.
            variable: Reserved for multiscale input; ignored for a `DataArray`.
            crs: The coordinate reference system, as anything [pyproj.CRS.from_user_input][pyproj.crs.CRS.from_user_input] accepts. If omitted it is read from GeoZarr `proj:code`, `proj:wkt2` or `proj:projjson` attrs, or taken as `EPSG:4326` when the spatial dims are named like longitude and latitude or have degree units.
            transform: The pixel-edge to CRS [`affine.Affine`](https://github.com/rasterio/affine). If omitted it is computed from the spatial coordinates, which are cell centers.
            tile_size: Pixels per tile side. If omitted, tiles follow the array's dask or Zarr chunks, as a whole number of chunks of at least 256 pixels, and are 512 pixels when there are no chunks.
            kwargs: parameters passed on to `__init__`. `min_zoom` defaults to the viewport zoom below which one tile would cover less than a quarter of its size on screen, so zoomed-out views do not request every tile; pass it to override.

        Returns:
            A new RasterLayer instance.

        """
        from lonboard.layer._raster_xarray import build_from_xarray

        return build_from_xarray(
            data,
            render=render,
            variable=variable,
            crs=crs,
            transform=transform,
            tile_size=tile_size,
            **kwargs,
        )

    _layer_type = t.Unicode("raster")

    _tileset: RasterTileset | None = RasterTilesetTrait(
        allow_none=True,
        default_value=None,
    ).tag(sync=True)  # type: ignore
    """The tile grid, as a [RasterTileset][lonboard.raster.RasterTileset].

    Its levels are coarsest first, and `fetch_tile` receives the index into
    `levels` as `z`. `None` means standard Web Mercator XYZ tiles, as PMTiles
    archives use.
    """

    _crs: CRS = ProjectionTrait().tag(sync=True)  # type: ignore

    render = RasterRenderTrait()
    """What the layer draws.

    For a layer of a color, this is a color of `rx.rgb` or `rx.rgba` of
    [raster-expr](https://pypi.org/project/raster-expr/): an expression of the bands of
    the source. Set a new color, and the map draws it at once. The browser runs the
    new shader on the tiles that it has, with no new request to Python. Each tile
    keeps its old colors until its new colors are ready.

    For a layer of a callback, this is the callback that renders each tile: the
    `render` of a source, or of [from_geotiff][lonboard.RasterLayer.from_geotiff],
    [from_pmtiles][lonboard.RasterLayer.from_pmtiles] or
    [from_xarray][lonboard.RasterLayer.from_xarray]. Set a new callback, and the
    browser asks Python for each tile in view again, with the new callback.

    A value that the layer cannot draw raises a `TraitError` at the line of the
    assignment, and the layer keeps the value that it had. Such a value is a color
    that reads an array that the source does not give, a callback for a layer of a
    color, or a color for a layer of a callback. If the browser cannot run the shader
    of a new color, the map shows the error, and it keeps the old colors. `render` is
    then the new color.

    !!! warning
        Expressions are experimental. This API can change in a later version.

    **Example:**

    ```py
    from IPython.display import display
    from sidecar import Sidecar

    red, green, blue, nir = naip
    layer = RasterLayer(naip, render=rx.rgb(nir, red, green))
    m = Map(layer)
    with Sidecar(title="Map", anchor="split-right"):
        display(m)
    ```

    In a later cell, the map draws the NDVI in gray:

    ```py
    nir_value, red_value = nir.astype("float32"), red.astype("float32")
    ndvi = (nir_value - red_value) / (nir_value + red_value)
    gray = ((ndvi + 1.0) * 127.5).astype("uint32")
    layer.render = rx.rgb(gray, gray, gray)
    ```
    """

    _shader = t.Unicode(allow_none=True, default_value=None)
    """The JSON text of the shader that the browser runs on each tile.

    `None` for a layer that draws the images of a `render` callback. The observer of
    `render` sets it.
    """

    _parameters = Dict(key_trait=Int(), value_trait=Instance(ParameterWidget)).tag(
        sync=True,
        **ipywidgets.widget_serialization,
    )
    """The widget of each parameter that `parameter` made, by the slot of the parameter.

    The browser gives the value of each widget to its slot in the shader.
    """

    _render_version = t.Int(0)
    """The count of the values that `render` took.

    When it changes, the browser draws the new value of `render`. For an expression,
    it runs the new shader on the tiles that it has. For a callback, it asks for each
    tile in view again.
    """

    _tile_size = t.Int(512)
    """The pixel dimension of the tiles, usually a power of 2.

    For geospatial viewports, tile size represents the target pixel width and height of each tile when rendered. Smaller tile sizes display the content at higher resolution, while the layer needs to load more tiles to fill the same viewport.

    For non-geospatial viewports, the tile size should correspond to the true pixel size of the tiles.

    - Default: `512`
    """

    zoom_offset = t.Int(0)
    """This offset changes the zoom level at which the tiles are fetched.  Needs to be an integer.

    - Default: `0`
    """

    max_zoom = t.Int(allow_none=True, default_value=None)
    """The max zoom level of the layer's data.

    When overzoomed (i.e. `zoom > maxZoom`), tiles from this level will be displayed.

    - Default: `null`
    """

    min_zoom = t.Int(0)
    """The min zoom level of the layer's data.

    When underzoomed (i.e. `zoom < minZoom`), the layer will not display any tiles
    unless `extent` is defined, to avoid issuing too many tile requests.

    - Default: 0
    """

    extent = t.List(
        t.Float(),
        allow_none=True,
        default_value=None,
        minlen=4,
        maxlen=4,
    )
    """The bounding box of the layer's data, in the form of `[minX, minY, maxX, maxY]`.

    If provided, the layer will only load and render the tiles that are needed to fill
    this box.

    - Default: `null`
    """

    max_cache_size = t.Int(allow_none=True, default_value=None)
    """The maximum number of tiles that can be cached.

    The tile cache keeps loaded tiles in memory even if they are no longer visible. It
    reduces the need to re-download the same data over and over again when the user
    pan/zooms around the map, providing a smoother experience.

    If not supplied, the number of tiles has no limit, and `max_cache_byte_size` is
    the limit of the cache. With `max_cache_byte_size=None` too, the limit is `5` times
    the number of tiles in the current viewport.

    - Default: `null`
    """

    max_cache_byte_size = t.Int(allow_none=True, default_value=256 * 1024 * 1024)
    """The maximum memory of the tiles that can be cached, in bytes.

    A tile of a layer that draws an expression counts its arrays on the GPU and its
    textures. A tile of a layer that draws the images of a callback counts 4 bytes for
    each pixel of its image.

    - Default: `256 * 1024 * 1024` (256 MiB)
    """

    # max_requests = t.Int(6)
    """Maximum number of concurrent getTileData calls. Default: 6."""

    debounce_time = t.Int(0)
    """Queue tile requests until no new tiles have been added for at least `debounceTime` milliseconds.

    If `debounceTime == 0`, tile requests are issued as quickly as the `maxRequests` concurrent request limit allows.

    If `debounceTime > 0`, tile requests are queued until a period of at least `debounceTime` milliseconds has passed without any new tiles being added to the queue. May reduce bandwidth usage and total loading time during interactive view transitions.

    - Default: `0`
    """

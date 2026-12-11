"""A new value of `RasterLayer.render` on a shown map, in the browser."""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING, Any

import morecantile
import numpy as np
import pytest
import raster_expr as rx
from ipywidgets import FloatSlider, jsdlink
from test_raster import SolidColorPMTilesReader, center_pixel, solid_png
from test_raster_expression import (
    DEVICE_LOST,
    LOSE_DEVICE,
    PROGRAM_DESTROYED,
    TILE_COUNT,
    canvas_image,
    color_matches,
    open_source,
    pixel_at,
    show,
    wait_for_error,
    wait_for_tiles,
)
from test_raster_parameter import (
    KEEP_TILES,
    check_colors,
    counters,
    wait_for_passes,
)
from test_utils import setup_map_widget

from lonboard import Map, RasterLayer
from lonboard._geoarrow.ops import Bbox
from lonboard.raster import EncodedImage
from tests.geotiff_files import gradient, write_geotiff

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from numpy.typing import NDArray
    from playwright.sync_api import Locator, Page

    from lonboard.raster import COGSource

# The color of each pixel of the first expression of a test, and of the second.
OLD_COLOR = (200, 0, 80)
NEW_COLOR = (0, 180, 0)

# Keep the runner of a layer, to look at it after a new value of `render`.
KEEP_RUNNER = """
(id) => {
  window.__keptRunner = window.__lonboardTileRunners.get(id);
  window.__removedRunner = window.__keptRunner;
}
"""

# Whether deck.gl released each tile that `KEEP_TILES` kept.
KEPT_TILES_RELEASED = "() => window.__keptTiles.map((tile) => tile.released)"

# The count of the tiles of the kept runner, and of its tiles with arrays on the GPU.
KEPT_RUNNER_STATE = """
() => ({
  tiles: window.__keptRunner.tileCount,
  inputsOnGpu: window.__keptRunner.counters.inputsOnGpu,
})
"""

# Make the first pipeline of the page wait 4 s: the runtime waits for the error
# scope of the pipeline, which is the first error scope of the device.
SLOW_FIRST_PIPELINE = """
() => {
  const popErrorScope = GPUDevice.prototype.popErrorScope;
  let first = true;
  GPUDevice.prototype.popErrorScope = function () {
    const scope = popErrorScope.call(this);
    if (!first) {
      return scope;
    }
    first = false;
    return scope.then((error) => new Promise((resolve) => setTimeout(() => resolve(error), 4000)));
  };
}
"""

# The text of the error of a shader that WebGPU refuses.
REFUSED = "WebGPU rejected the compute shader"


def gradient_source(tmp_path: Path) -> COGSource:
    return open_source(
        write_geotiff(tmp_path / "gradient.tif", gradient(3, 256, np.uint8)),
    )


def solid(source: COGSource, color: tuple[int, int, int]) -> rx.Color:
    """Return an expression that draws each pixel of `source` in `color`."""
    red, green, blue = source
    return rx.rgb(red * 0 + color[0], green * 0 + color[1], blue * 0 + color[2])


def count_pixels(image: Any, color: tuple[int, int, int]) -> int:
    """Return the count of the pixels of a screenshot that have `color`."""
    pixels = np.asarray(image, dtype=np.int16)
    close = np.abs(pixels - np.array(color, dtype=np.int16)) <= 2
    return int(np.count_nonzero(close.all(axis=-1)))


def slow_fetch(layer: RasterLayer, is_slow: Callable[[int, int], bool]) -> None:
    """Make Python wait 4 s before it fetches each tile at `(x, y)` that `is_slow` names."""
    fetch_tile = layer._fetch_tile

    async def fetch(x: int, y: int, z: int) -> Any:
        if is_slow(x, y):
            await asyncio.sleep(4)
        return await fetch_tile(x=x, y=y, z=z)

    layer._fetch_tile = fetch


def wait_for_tile_count(page_session: Page, layer: RasterLayer, count: int) -> None:
    """Wait until the runner of a layer keeps `count` tiles, for 10 s at most."""
    for _ in range(100):
        if page_session.evaluate(TILE_COUNT, layer.model_id) >= count:
            return
        page_session.wait_for_timeout(100)


def count_requests(layer: RasterLayer) -> list[tuple[int, int, int]]:
    """Keep each tile that Python fetches for the layer, and return the list."""
    requests = []
    fetch_tile = layer._fetch_tile

    async def count_and_fetch(x: int, y: int, z: int) -> Any:
        requests.append((x, y, z))
        return await fetch_tile(x=x, y=y, z=z)

    layer._fetch_tile = count_and_fetch
    return requests


def permuted_color(data: NDArray[np.uint8]) -> NDArray[np.uint8]:
    """Return the colors of `rx.rgb(blue, red, green)` for the bands `data`."""
    red, green, blue = data
    return np.stack([blue, red, green, np.full_like(red, 255)], axis=-1)


@pytest.mark.usefixtures("solara_test")
def test_a_new_expression_draws_each_tile_again(page_session, tmp_path):
    source = gradient_source(tmp_path)
    red, green, blue = source
    layer = RasterLayer(source, render=rx.rgb(red, green, blue))
    requests = count_requests(layer)
    show(page_session, layer)
    tiles = wait_for_tiles(page_session, layer)
    first_requests = len(requests)
    page_session.evaluate(KEEP_RUNNER, layer.model_id)

    layer.render = rx.rgb(blue, red, green)
    assert wait_for_tiles(page_session, layer) == tiles

    assert check_colors(page_session, layer, source, permuted_color) == tiles
    assert not page_session.evaluate(
        "(id) => window.__lonboardTileRunners.get(id) === window.__keptRunner",
        layer.model_id,
    )
    # The first version asks Python for each tile in view again.
    assert len(requests) - first_requests == first_requests


@pytest.mark.usefixtures("solara_test")
def test_a_new_expression_frees_the_runner_of_the_old_one(page_session, tmp_path):
    source = gradient_source(tmp_path)
    red, green, blue = source
    layer = RasterLayer(source, render=rx.rgb(red, green, blue))
    show(page_session, layer)
    assert wait_for_tiles(page_session, layer) > 0
    kept = page_session.evaluate(KEEP_TILES, layer.model_id)
    page_session.evaluate(KEEP_RUNNER, layer.model_id)
    assert not page_session.evaluate(PROGRAM_DESTROYED)

    layer.render = rx.rgb(blue, red, green)
    assert wait_for_tiles(page_session, layer) > 0

    # The textures and the arrays of each tile of the old runner, and its values.
    assert page_session.evaluate(KEPT_TILES_RELEASED) == [True] * kept
    assert page_session.evaluate(KEPT_RUNNER_STATE) == {"tiles": 0, "inputsOnGpu": 0}
    assert page_session.evaluate(PROGRAM_DESTROYED)


@pytest.mark.usefixtures("solara_test")
def test_a_change_while_the_page_makes_the_runner_draws_the_new_expression(
    page_session,
    tmp_path,
):
    # The runner of the first shader is ready 3 s after the change.
    page_session.evaluate(SLOW_FIRST_PIPELINE)
    source = gradient_source(tmp_path)
    red, green, blue = source
    layer = RasterLayer(source, render=rx.rgb(red, green, blue))
    show(page_session, layer)
    page_session.wait_for_timeout(1000)

    layer.render = rx.rgb(blue, red, green)
    tiles = wait_for_tiles(page_session, layer)
    # The runner of the old shader is ready, and the layer drops it.
    page_session.wait_for_timeout(3000)

    assert page_session.evaluate(TILE_COUNT, layer.model_id) == tiles
    assert check_colors(page_session, layer, source, permuted_color) == tiles
    assert layer._error_output.outputs == ()


@pytest.mark.usefixtures("solara_test")
def test_no_tile_of_the_old_expression_stays_beside_the_new_ones(
    page_session,
    tmp_path,
):
    source = gradient_source(tmp_path)
    layer = RasterLayer(source, render=solid(source, OLD_COLOR))
    _, canvas = show(page_session, layer)
    tiles = wait_for_tiles(page_session, layer)
    assert count_pixels(canvas_image(page_session, canvas), OLD_COLOR) > 0

    # The 4 tiles of the second column load 4 s after the others.
    slow_fetch(layer, lambda x, _: x == 1)
    layer.render = solid(source, NEW_COLOR)
    wait_for_tile_count(page_session, layer, tiles - 4)

    loading = canvas_image(page_session, canvas)
    assert page_session.evaluate(TILE_COUNT, layer.model_id) < tiles
    assert count_pixels(loading, NEW_COLOR) > 0
    assert count_pixels(loading, OLD_COLOR) == 0

    wait_for_tile_count(page_session, layer, tiles)
    loaded = canvas_image(page_session, canvas)
    assert count_pixels(loaded, OLD_COLOR) == 0


@pytest.mark.usefixtures("solara_test")
def test_an_old_tile_that_loads_after_the_change_does_not_draw(
    page_session,
    tmp_path,
):
    source = gradient_source(tmp_path)
    layer = RasterLayer(source, render=solid(source, OLD_COLOR))
    # Each tile of the old expression loads after the change.
    slow = [True]
    slow_fetch(layer, lambda _x, _y: slow[0])
    _, canvas = show(page_session, layer)
    page_session.wait_for_timeout(1000)
    page_session.evaluate(KEEP_RUNNER, layer.model_id)

    slow[0] = False
    layer.render = solid(source, NEW_COLOR)
    tiles = wait_for_tiles(page_session, layer)
    # The tiles of the old expression come from Python after 4 s.
    page_session.wait_for_timeout(4000)

    assert count_pixels(canvas_image(page_session, canvas), OLD_COLOR) == 0
    assert (
        check_colors(
            page_session,
            layer,
            source,
            lambda data: np.broadcast_to(
                np.array([*NEW_COLOR, 255], dtype=np.uint8),
                (*data.shape[1:], 4),
            ),
        )
        == tiles
    )
    assert page_session.evaluate(
        "() => ({ ...window.__keptRunner.counters, tiles: window.__keptRunner.tileCount })",
    ) == {
        "pipelines": 1,
        "uploads": 0,
        "inputsOnGpu": 0,
        "dispatches": 0,
        "passes": 0,
        "tiles": 0,
    }


@pytest.mark.usefixtures("solara_test")
def test_a_runner_that_is_destroyed_during_a_load_keeps_no_tile(
    page_session,
    tmp_path,
):
    source = gradient_source(tmp_path)
    layer = RasterLayer(source, render=rx.rgb(*source))
    show(page_session, layer)
    assert wait_for_tiles(page_session, layer) > 0

    # A tile of 4 by 4 pixels whose load ends after the layer destroyed the runner.
    load = page_session.evaluate(
        """async (id) => {
          const runner = window.__lonboardTileRunners.get(id);
          const [input] = runner.program.pipeline.inputs;
          const tile = {
            width: 4,
            height: 4,
            arrays: new Map([[input.name, { data: new Uint8Array(4 * 4 * 3), axes: input.axes }]]),
            masks: new Map(),
          };
          const index = { x: 0, y: 0, z: 0 };
          const loading = runner.loadTile(tile, { device: window.__deck.device, index });
          runner.destroy();
          let error = null;
          try {
            await loading;
          } catch (thrown) {
            error = String(thrown);
          }
          return { error, tiles: runner.tileCount, inputsOnGpu: runner.counters.inputsOnGpu };
        }""",
        layer.model_id,
    )

    assert load == {
        "error": "Error: The layer destroyed this runner of the shader",
        "tiles": 0,
        "inputsOnGpu": 0,
    }


def threshold_colors(
    data: NDArray[np.uint8],
    threshold: float,
) -> NDArray[np.uint8]:
    """Return the colors of the second expression of the slider tests."""
    red, green, blue = data
    alpha = np.full_like(red, 255)
    return np.stack([red, np.where(green > threshold, green, 0), blue, alpha], axis=-1)


@pytest.mark.usefixtures("solara_test")
def test_a_slider_linked_before_the_change_moves_the_map_after_it(
    page_session,
    tmp_path,
):
    source = gradient_source(tmp_path)
    red, green, blue = source
    threshold = rx.param(100.0)
    layer = RasterLayer(
        source,
        render=rx.rgb(rx.where(red > threshold, red, 0), green, blue),
    )
    slider = FloatSlider(value=100.0, min=0.0, max=255.0)
    jsdlink((slider, "value"), (layer.parameter(threshold), "value"))
    show(page_session, layer)
    assert wait_for_tiles(page_session, layer) > 0
    slider.value = 150.0

    # `gain` comes first, so `threshold` has another slot in the new expression.
    gain = rx.param(1.0)
    layer.render = rx.rgb(
        (red * gain).astype("uint32"),
        rx.where(green > threshold, green, 0),
        blue,
    )
    tiles = wait_for_tiles(page_session, layer)
    passes = counters(page_session, layer)["passes"]
    assert (
        check_colors(
            page_session,
            layer,
            source,
            lambda data: threshold_colors(data, 150.0),
        )
        == tiles
    )

    slider.value = 180.0
    wait_for_passes(page_session, layer, passes + 1)
    assert (
        check_colors(
            page_session,
            layer,
            source,
            lambda data: threshold_colors(data, 180.0),
        )
        == tiles
    )


@pytest.mark.usefixtures("solara_test")
def test_a_slider_of_a_parameter_that_the_new_expression_does_not_use_does_nothing(
    page_session,
    tmp_path,
):
    source = gradient_source(tmp_path)
    red, green, blue = source
    threshold = rx.param(100.0)
    layer = RasterLayer(
        source,
        render=rx.rgb(rx.where(red > threshold, red, 0), green, blue),
    )
    slider = FloatSlider(value=100.0, min=0.0, max=255.0)
    jsdlink((slider, "value"), (layer.parameter(threshold), "value"))
    show(page_session, layer)
    assert wait_for_tiles(page_session, layer) > 0

    layer.render = rx.rgb(blue, red, green)
    tiles = wait_for_tiles(page_session, layer)
    before = counters(page_session, layer)

    slider.value = 180.0
    page_session.wait_for_timeout(1500)
    assert counters(page_session, layer) == before
    assert check_colors(page_session, layer, source, permuted_color) == tiles
    assert layer._error_output.outputs == ()


def refused_shader(layer: RasterLayer) -> str:
    """Return the shader of a layer with WGSL that WebGPU refuses."""
    shader = json.loads(layer._shader)
    shader["wgsl"] += "\nfn broken() { undefined_function(); }\n"
    return json.dumps(shader)


def error_count(layer: RasterLayer, text: str) -> int:
    """Return the count of the texts under the map of a layer that have `text`."""
    return sum(text in output["text"] for output in layer._error_output.outputs)


@pytest.mark.usefixtures("solara_test")
def test_the_error_of_the_old_shader_does_not_hide_the_error_of_the_new_one(
    page_session,
    tmp_path,
):
    source = gradient_source(tmp_path)
    layer = RasterLayer(source, render=rx.rgb(*source))
    layer._shader = refused_shader(layer)
    show(page_session, layer)
    wait_for_error(page_session, layer, REFUSED)
    assert error_count(layer, REFUSED) == 1

    # raster-expr makes no shader that WebGPU refuses. So the new value of `render`
    # of this test has the same broken shader, which gives the same text.
    layer._render_version += 1
    for _ in range(40):
        if error_count(layer, REFUSED) == 2:
            break
        page_session.wait_for_timeout(250)

    assert error_count(layer, REFUSED) == 2
    assert page_session.evaluate(TILE_COUNT, layer.model_id) == 0


@pytest.mark.usefixtures("solara_test")
def test_a_new_expression_draws_after_a_shader_that_webgpu_refuses(
    page_session,
    tmp_path,
):
    source = gradient_source(tmp_path)
    red, green, blue = source
    layer = RasterLayer(source, render=rx.rgb(red, green, blue))
    layer._shader = refused_shader(layer)
    show(page_session, layer)
    wait_for_error(page_session, layer, REFUSED)

    layer.render = rx.rgb(blue, red, green)
    tiles = wait_for_tiles(page_session, layer)

    assert check_colors(page_session, layer, source, permuted_color) == tiles
    assert error_count(layer, REFUSED) == 1


@pytest.mark.usefixtures("solara_test")
def test_a_lost_device_after_a_change_shows_its_text(page_session, tmp_path):
    source = gradient_source(tmp_path)
    red, green, blue = source
    layer = RasterLayer(source, render=rx.rgb(red, green, blue))
    show(page_session, layer)
    assert wait_for_tiles(page_session, layer) > 0
    layer.render = rx.rgb(blue, red, green)
    assert wait_for_tiles(page_session, layer) > 0

    page_session.evaluate(LOSE_DEVICE, layer.model_id)

    assert DEVICE_LOST in wait_for_error(page_session, layer, DEVICE_LOST)


def wait_for_center(
    page_session: Page,
    canvas: Locator,
    color: tuple[int, int, int],
) -> tuple[int, int, int]:
    """Wait until the center of the map has `color`, and return the color it has."""
    pixel = center_pixel(page_session, canvas)
    for _ in range(60):
        if color_matches(pixel, color):
            break
        page_session.wait_for_timeout(250)
        pixel = center_pixel(page_session, canvas)
    return pixel


def image_of(color: tuple[int, int, int]) -> Callable[[Any], EncodedImage]:
    """Return a callback that renders each tile as a PNG of one color."""
    png = solid_png(color)

    def render(tile: Any) -> EncodedImage:  # noqa: ARG001
        return EncodedImage(data=png, media_type="image/png")

    return render


@pytest.mark.usefixtures("solara_test")
def test_a_new_callback_draws_its_images_in_a_tile_matrix_set(page_session):
    async def fetch_tile(x: int, y: int, z: int) -> None:  # noqa: ARG001
        return None

    layer = RasterLayer._from_tiles(
        _tile_matrix_set=morecantile.tms.get("WebMercatorQuad"),
        _crs="EPSG:3857",
        _fetch_tile=fetch_tile,
        _render_tile=image_of(OLD_COLOR),
        _bounds=Bbox(-180, -85, 180, 85),
    )
    m = Map(layer, view_state={"longitude": 0, "latitude": 0, "zoom": 3})
    m.basemap = None
    canvas = setup_map_widget(page_session, m)
    assert color_matches(wait_for_center(page_session, canvas, OLD_COLOR), OLD_COLOR)

    layer.render = image_of(NEW_COLOR)

    assert color_matches(wait_for_center(page_session, canvas, NEW_COLOR), NEW_COLOR)
    assert count_pixels(canvas_image(page_session, canvas), OLD_COLOR) == 0


@pytest.mark.usefixtures("solara_test")
def test_a_new_callback_draws_its_images_in_the_tiles_of_web_mercator(page_session):
    layer = RasterLayer.from_pmtiles(SolidColorPMTilesReader())  # type: ignore[arg-type]
    m = Map(layer, view_state={"longitude": 0, "latitude": 0, "zoom": 3})
    m.basemap = None
    canvas = setup_map_widget(page_session, m)
    assert color_matches(wait_for_center(page_session, canvas, OLD_COLOR), OLD_COLOR)

    # At zoom 3, the tiles of 512 pixels north west of the center and south east
    # of it are (3, 3) and (4, 4). The first loads 4 s after the others.
    slow_fetch(layer, lambda x, y: (x, y) == (3, 3))
    layer.render = image_of(NEW_COLOR)
    south_east = pixel_at(page_session, canvas, 50, 50)
    for _ in range(40):
        if color_matches(south_east, NEW_COLOR):
            break
        page_session.wait_for_timeout(100)
        south_east = pixel_at(page_session, canvas, 50, 50)

    loading = canvas_image(page_session, canvas)
    assert color_matches(south_east, NEW_COLOR)
    assert not color_matches(pixel_at(page_session, canvas, -50, -50), NEW_COLOR)
    assert count_pixels(loading, OLD_COLOR) == 0

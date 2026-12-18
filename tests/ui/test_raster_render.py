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
from raster_expr.client import Program
from test_raster import SolidColorPMTilesReader, center_pixel, solid_png
from test_raster_expression import (
    DEVICE_LOST,
    LOSE_DEVICE,
    TILE_COUNT,
    VIEW_STATE,
    before_each_fetch,
    canvas_image,
    color_matches,
    count_requests,
    open_source,
    pixel_at,
    show,
    wait_for_error,
    wait_for_tiles,
)
from test_raster_parameter import check_colors, counters, wait_for_passes
from test_utils import setup_map_widget

from lonboard import Map, RasterLayer
from lonboard._geoarrow.ops import Bbox
from lonboard.raster import AffineTileset, COGSource, EncodedImage
from lonboard.raster._source._base import TileArray, TileArrays
from tests.geotiff_files import gradient, write_geotiff

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from pathlib import Path

    from async_geotiff import Tile
    from numpy.typing import NDArray
    from playwright.sync_api import Locator, Page
    from raster_expr.client import Input

# The color of each pixel of the first expression of a test, and of the second.
OLD_COLOR = (200, 0, 80)
NEW_COLOR = (0, 180, 0)

# Keep the runner of a layer, to look at it after a new value of `render`.
KEEP_RUNNER = "(id) => { window.__keptRunner = window.__lonboardTileRunners.get(id); }"

# Whether the layer draws with the runner that `KEEP_RUNNER` kept.
SAME_RUNNER = "(id) => window.__lonboardTileRunners.get(id) === window.__keptRunner"

# Keep the values of the parameters of the runner of a layer.
KEEP_VALUES = """
(id) => { window.__keptValues = window.__lonboardTileRunners.get(id).program.values; }
"""

# Whether the buffer of the values that `KEEP_VALUES` kept is destroyed. A write into
# a destroyed buffer is a validation error of WebGPU.
KEPT_VALUES_DESTROYED = """
async () => {
  const { device, buffer } = window.__keptValues;
  device.pushErrorScope("validation");
  device.queue.writeBuffer(buffer, 0, new Uint8Array(4));
  return (await device.popErrorScope()) !== null;
}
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

# Make each read back from the GPU wait 2 s while `window.__slowReadBack` is true:
# the runtime waits for `mapAsync` of a buffer to read the colors back.
SLOW_READ_BACK = """
() => {
  const mapAsync = GPUBuffer.prototype.mapAsync;
  window.__slowReadBack = false;
  GPUBuffer.prototype.mapAsync = async function (...args) {
    if (window.__slowReadBack) {
      await new Promise((resolve) => setTimeout(resolve, 2000));
    }
    return mapAsync.apply(this, args);
  };
}
"""

# Hold the end of each read back that starts while `window.__holdReadBack` is true,
# until `window.__releaseReadBacks()`, which returns their count. The map of the
# buffer runs at once, so a released read back ends in microtasks.
HOLD_READ_BACK = """
() => {
  const mapAsync = GPUBuffer.prototype.mapAsync;
  const held = [];
  window.__holdReadBack = false;
  window.__heldReadBacks = () => held.length;
  window.__releaseReadBacks = () => {
    const released = held.splice(0);
    for (const release of released) {
      release();
    }
    return released.length;
  };
  GPUBuffer.prototype.mapAsync = function (...args) {
    const mapped = mapAsync.apply(this, args);
    if (!window.__holdReadBack) {
      return mapped;
    }
    return new Promise((resolve, reject) => {
      held.push(() => mapped.then(resolve, reject));
    });
  };
}
"""

# Make the next read back that starts after `window.__failReadBack` is set fail,
# after 2 s.
FAIL_READ_BACK = """
() => {
  const mapAsync = GPUBuffer.prototype.mapAsync;
  window.__failReadBack = false;
  GPUBuffer.prototype.mapAsync = async function (...args) {
    if (window.__failReadBack) {
      window.__failReadBack = false;
      await new Promise((resolve) => setTimeout(resolve, 2000));
      throw new Error("The test fails this read back");
    }
    return mapAsync.apply(this, args);
  };
}
"""

# Destroy the textures of each tile, as the runner does when the layer drops it, and
# draw before deck.gl updates its layers. Return the error of WebGL: 0 is no error.
DRAW_AFTER_RELEASE = """
(id) => {
  const runner = window.__lonboardTileRunners.get(id);
  const { gl } = window.__deck.device;
  while (gl.getError() !== gl.NO_ERROR) {}
  for (const record of [...runner.records]) {
    runner.release(record);
  }
  window.__deck.redraw("test");
  return gl.getError();
}
"""

# Make the next pipeline of the page wait 3 s after `window.__slowPipeline` is set:
# the runtime waits for the error scope of a pipeline, and no run of a tile comes
# between.
SLOW_NEXT_PIPELINE = """
() => {
  const popErrorScope = GPUDevice.prototype.popErrorScope;
  window.__slowPipeline = false;
  GPUDevice.prototype.popErrorScope = function () {
    const scope = popErrorScope.call(this);
    if (!window.__slowPipeline) {
      return scope;
    }
    window.__slowPipeline = false;
    return scope.then((error) => new Promise((resolve) => setTimeout(() => resolve(error), 3000)));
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


def solid_colors(
    color: tuple[int, int, int],
) -> Callable[[NDArray[np.uint8]], NDArray[np.uint8]]:
    """Return the colors of `solid` for the bands of a tile."""

    def colors(data: NDArray[np.uint8]) -> NDArray[np.uint8]:
        rgba = np.array([*color, 255], dtype=np.uint8)
        return np.broadcast_to(rgba, (*data.shape[1:], 4))

    return colors


def count_pixels(image: Any, color: tuple[int, int, int]) -> int:
    """Return the count of the pixels of a screenshot that have `color`."""
    pixels = np.asarray(image, dtype=np.int16)
    close = np.abs(pixels - np.array(color, dtype=np.int16)) <= 2
    return int(np.count_nonzero(close.all(axis=-1)))


def slow_fetch(
    layer: RasterLayer,
    is_slow: Callable[[int, int], bool],
    seconds: float = 4,
) -> None:
    """Make Python wait before it fetches each tile at `(x, y)` that `is_slow` names."""

    async def wait(x: int, y: int, _z: int) -> None:
        if is_slow(x, y):
            await asyncio.sleep(seconds)

    before_each_fetch(layer, wait)


def true_color(data: NDArray[np.uint8]) -> NDArray[np.uint8]:
    """Return the colors of `rx.rgb(red, green, blue)` for the bands `data`."""
    red, green, blue = data
    return np.stack([red, green, blue, np.full_like(red, 255)], axis=-1)


def permuted_color(data: NDArray[np.uint8]) -> NDArray[np.uint8]:
    """Return the colors of `rx.rgb(blue, red, green)` for the bands `data`."""
    red, green, blue = data
    return np.stack([blue, red, green, np.full_like(red, 255)], axis=-1)


@pytest.mark.usefixtures("solara_test")
def test_a_new_expression_runs_on_the_tiles_that_the_page_has(page_session, tmp_path):
    source = gradient_source(tmp_path)
    red, green, blue = source
    layer = RasterLayer(source, render=rx.rgb(red, green, blue))
    requests = count_requests(layer)
    show(page_session, layer)
    assert wait_for_tiles(page_session, layer) == 16
    page_session.evaluate(KEEP_RUNNER, layer.model_id)
    before = counters(page_session, layer)
    requested = len(requests)

    layer.render = rx.rgb(blue, red, green)
    after = wait_for_passes(page_session, layer, before["passes"] + 1)

    # No tile request and no upload: one more pipeline, and one run of each tile.
    assert {
        "requests": len(requests) - requested,
        "uploads": after["uploads"] - before["uploads"],
        "pipelines": after["pipelines"] - before["pipelines"],
        "dispatches": after["dispatches"] - before["dispatches"],
    } == {"requests": 0, "uploads": 0, "pipelines": 1, "dispatches": 16}
    assert page_session.evaluate(SAME_RUNNER, layer.model_id)
    assert check_colors(page_session, layer, source, permuted_color) == 16


@pytest.mark.usefixtures("solara_test")
def test_a_new_expression_frees_the_values_of_the_old_one(page_session, tmp_path):
    source = gradient_source(tmp_path)
    red, green, blue = source
    threshold = rx.param(100.0)
    layer = RasterLayer(
        source,
        render=rx.rgb(rx.where(red > threshold, red, 0), green, blue),
    )
    show(page_session, layer)
    assert wait_for_tiles(page_session, layer) > 0
    page_session.evaluate(KEEP_VALUES, layer.model_id)
    before = counters(page_session, layer)
    assert not page_session.evaluate(KEPT_VALUES_DESTROYED)

    layer.render = rx.rgb(blue, red, green)
    after = wait_for_passes(page_session, layer, before["passes"] + 1)

    assert page_session.evaluate(KEPT_VALUES_DESTROYED)
    # The arrays of each tile stay on the GPU.
    assert (after["inputsOnGpu"], after["tiles"]) == (
        before["inputsOnGpu"],
        before["tiles"],
    )


@pytest.mark.usefixtures("solara_test")
def test_the_old_colors_stay_until_the_pass_writes_the_new_ones(page_session, tmp_path):
    page_session.evaluate(SLOW_READ_BACK)
    source = gradient_source(tmp_path)
    layer = RasterLayer(source, render=solid(source, OLD_COLOR))
    _, canvas = show(page_session, layer)
    assert wait_for_tiles(page_session, layer) > 0
    passes = counters(page_session, layer)["passes"]
    old = count_pixels(canvas_image(page_session, canvas), OLD_COLOR)
    assert old > 0

    # The pass of the new expression reads its colors back after 2 s.
    page_session.evaluate("() => { window.__slowReadBack = true; }")
    layer.render = solid(source, NEW_COLOR)
    page_session.wait_for_timeout(1000)
    during = canvas_image(page_session, canvas)
    page_session.evaluate("() => { window.__slowReadBack = false; }")
    wait_for_passes(page_session, layer, passes + 1)
    after = canvas_image(page_session, canvas)

    # The layer is never empty: the old colors cover each tile until the new ones.
    assert (count_pixels(during, OLD_COLOR), count_pixels(during, NEW_COLOR)) == (
        old,
        0,
    )
    assert (count_pixels(after, OLD_COLOR), count_pixels(after, NEW_COLOR)) == (0, old)


@pytest.mark.usefixtures("solara_test")
def test_a_change_during_a_pass_draws_the_newest_expression(page_session, tmp_path):
    page_session.evaluate(SLOW_READ_BACK)
    source = gradient_source(tmp_path)
    layer = RasterLayer(source, render=solid(source, OLD_COLOR))
    requests = count_requests(layer)
    show(page_session, layer)
    tiles = wait_for_tiles(page_session, layer)
    passes = counters(page_session, layer)["passes"]
    requested = len(requests)

    # The pass of the first new expression reads its colors back after 2 s, and
    # the second new expression comes during it.
    page_session.evaluate("() => { window.__slowReadBack = true; }")
    layer.render = solid(source, NEW_COLOR)
    page_session.wait_for_timeout(700)
    page_session.evaluate("() => { window.__slowReadBack = false; }")
    newest = (40, 40, 200)
    layer.render = solid(source, newest)
    after = wait_for_passes(page_session, layer, passes + 2)

    assert check_colors(page_session, layer, source, solid_colors(newest)) == tiles
    assert (after["passes"] - passes, len(requests)) == (2, requested)


@pytest.mark.usefixtures("solara_test")
def test_a_change_during_a_pass_that_fails_draws_the_newest_expression(
    page_session,
    tmp_path,
):
    # Only a page has a pass on the GPU that can fail.
    page_session.evaluate(FAIL_READ_BACK)
    source = gradient_source(tmp_path)
    layer = RasterLayer(source, render=solid(source, OLD_COLOR))
    show(page_session, layer)
    tiles = wait_for_tiles(page_session, layer)

    # The pass of the first new expression fails after 2 s, and the second new
    # expression comes during it.
    page_session.evaluate("() => { window.__failReadBack = true; }")
    layer.render = solid(source, NEW_COLOR)
    page_session.wait_for_timeout(700)
    newest = (40, 40, 200)
    layer.render = solid(source, newest)

    failed = "The test fails this read back"
    assert failed in wait_for_error(page_session, layer, failed)
    assert wait_for_tiles(page_session, layer) == tiles
    assert check_colors(page_session, layer, source, solid_colors(newest)) == tiles


@pytest.mark.usefixtures("solara_test")
def test_a_draw_before_the_next_update_of_deck_gl_reads_no_destroyed_texture(
    page_session,
    tmp_path,
):
    # Only a page has a draw of deck.gl between a change and its next update.
    source = gradient_source(tmp_path)
    layer = RasterLayer(source, render=solid(source, OLD_COLOR))
    show(page_session, layer)
    assert wait_for_tiles(page_session, layer) > 0

    assert page_session.evaluate(DRAW_AFTER_RELEASE, layer.model_id) == 0


@pytest.mark.usefixtures("solara_test")
def test_a_pipeline_of_an_older_value_that_is_ready_last_draws_nothing(
    page_session,
    tmp_path,
):
    page_session.evaluate(SLOW_NEXT_PIPELINE)
    source = gradient_source(tmp_path)
    layer = RasterLayer(source, render=solid(source, OLD_COLOR))
    show(page_session, layer)
    tiles = wait_for_tiles(page_session, layer)

    # The pipeline of the first new value is ready 3 s after it, and the pipeline of
    # the second new value at once.
    page_session.evaluate("() => { window.__slowPipeline = true; }")
    layer.render = solid(source, NEW_COLOR)
    page_session.wait_for_timeout(300)
    newest = (40, 40, 200)
    layer.render = solid(source, newest)
    page_session.wait_for_timeout(4000)

    assert check_colors(page_session, layer, source, solid_colors(newest)) == tiles


@pytest.mark.usefixtures("solara_test")
def test_a_tile_that_loads_during_the_change_draws_the_new_expression(
    page_session,
    tmp_path,
):
    source = gradient_source(tmp_path)
    layer = RasterLayer(source, render=solid(source, OLD_COLOR))
    m, canvas = show(page_session, layer)
    tiles = wait_for_tiles(page_session, layer)

    # At zoom 6, the map shows the 4 tiles of the middle level, which Python sends
    # 2 s after the request. The new expression comes before them.
    slow_fetch(layer, lambda _x, _y: True, seconds=2)
    m.set_view_state(zoom=6)
    page_session.wait_for_timeout(500)
    layer.render = solid(source, NEW_COLOR)
    page_session.wait_for_timeout(3000)

    assert page_session.evaluate(TILE_COUNT, layer.model_id) == tiles + 4
    assert (
        check_colors(page_session, layer, source, solid_colors(NEW_COLOR)) == tiles + 4
    )
    assert count_pixels(canvas_image(page_session, canvas), OLD_COLOR) == 0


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
    page_session.wait_for_timeout(3000)
    tiles = wait_for_tiles(page_session, layer)

    assert check_colors(page_session, layer, source, permuted_color) == tiles
    assert layer._error_output.outputs == ()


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


class TwoArraySource(COGSource):
    """A source that gives the array of a GeoTIFF two times, by two names."""

    def __init__(self, geotiff: Any) -> None:
        super().__init__(geotiff)
        self._copy_name = f"{self._name}-copy"
        self.asked: list[tuple[str, ...]] = []
        """The names of the arrays of each request of the page."""

    def copy(self) -> rx.Expr:
        """Return the second array, which has the elements of the first."""
        dims = [
            (name, rx.Y if name == "y" else rx.X if name == "x" else len(self))
            for name in self._dimensions
        ]
        return rx.input(self._copy_name, dtype=self._dtype, dims=dims)

    def _input(self, name: str) -> Input | None:
        if name != self._copy_name:
            return super()._input(name)

        return Program(self.copy()[0].astype("float32")).inputs[name]

    async def _fetch_arrays(
        self,
        x: int,
        y: int,
        z: int,
        names: Sequence[str],
    ) -> TileArrays:
        self.asked.append(tuple(names))
        arrays = self._tile_arrays(await self._fetch_tile(x, y, z, names))
        [array] = arrays.arrays
        copy = TileArray(name=self._copy_name, data=array.data, axes=array.axes)
        return TileArrays(
            width=arrays.width,
            height=arrays.height,
            arrays=tuple(named for named in (array, copy) if named.name in names),
        )


@pytest.mark.usefixtures("solara_test")
def test_the_page_asks_for_each_array_of_a_tile_one_time(page_session, tmp_path):
    path = write_geotiff(tmp_path / "gradient.tif", gradient(3, 256, np.uint8))
    source = TwoArraySource(open_source(path)._geotiff)
    red, green, blue = source
    copy_red, copy_green, copy_blue = source.copy()
    layer = RasterLayer(source, render=rx.rgb(red, green, blue))
    show(page_session, layer)
    tiles = wait_for_tiles(page_session, layer)
    page_session.evaluate(KEEP_RUNNER, layer.model_id)
    assert source.asked == [(source._name,)] * tiles
    source.asked.clear()

    # The new expression reads the second array, which the page does not have.
    layer.render = rx.rgb(copy_blue, copy_red, copy_green)
    page_session.wait_for_timeout(1000)
    assert wait_for_tiles(page_session, layer) == tiles
    assert check_colors(page_session, layer, source, permuted_color) == tiles
    assert source.asked == [(source._copy_name,)] * tiles
    source.asked.clear()

    # The page has both arrays now, in each order and alone.
    passes = counters(page_session, layer)["passes"]
    for render, colors in [
        (rx.rgb(red, copy_green, blue), true_color),
        (rx.rgb(copy_blue, red, green), permuted_color),
        (rx.rgb(red, green, blue), true_color),
    ]:
        layer.render = render
        passes += 1
        wait_for_passes(page_session, layer, passes)
        assert check_colors(page_session, layer, source, colors) == tiles

    assert source.asked == []
    assert page_session.evaluate(SAME_RUNNER, layer.model_id)
    assert counters(page_session, layer)["inputsOnGpu"] == tiles


@pytest.mark.usefixtures("solara_test")
def test_two_sources_whose_arrays_have_one_name_draw_their_own_data(
    page_session,
    tmp_path,
):
    data = gradient(3, 256, np.uint8)
    first = open_source(write_geotiff(tmp_path / "first.tif", data))
    second = open_source(write_geotiff(tmp_path / "second.tif", 255 - data))
    second._name = first._name
    second._names = first._names
    m, _ = show(page_session, RasterLayer(first, render=rx.rgb(*first)))
    layer = RasterLayer(second, render=rx.rgb(*second))

    # The page has the arrays of the first source when it draws the second one.
    page_session.wait_for_timeout(3000)
    m.add_layer(layer)

    tiles = wait_for_tiles(page_session, layer)
    assert tiles > 0
    assert check_colors(page_session, layer, second, true_color) == tiles


@pytest.mark.usefixtures("solara_test")
def test_a_tile_that_waits_for_an_array_shows_a_coarser_tile_of_the_new_expression(
    page_session,
    tmp_path,
):
    path = write_geotiff(tmp_path / "gradient.tif", gradient(3, 256, np.uint8))
    source = TwoArraySource(open_source(path)._geotiff)
    copy_red, copy_green, copy_blue = source.copy()
    old = solid(source, OLD_COLOR)
    new = rx.rgb(
        copy_red * 0 + NEW_COLOR[0],
        copy_green * 0 + NEW_COLOR[1],
        copy_blue * 0 + NEW_COLOR[2],
    )
    layer = RasterLayer(source, render=new)

    # The page gets the array of the new expression for the middle level only, and
    # the array of the old one for the finest level too.
    m, canvas = show(page_session, layer, {**VIEW_STATE, "zoom": 6})
    wait_for_tiles(page_session, layer)
    layer.render = old
    page_session.wait_for_timeout(1000)
    m.set_view_state(zoom=7)
    page_session.wait_for_timeout(1000)
    wait_for_tiles(page_session, layer)
    shown = count_pixels(canvas_image(page_session, canvas), OLD_COLOR)
    assert shown > 0

    slow_fetch(layer, lambda _x, _y: True)
    asked = len(source.asked)
    layer.render = new
    page_session.wait_for_timeout(2000)

    # Python did not answer yet, so each tile of the finest level lacks its array.
    assert len(source.asked) == asked
    image = canvas_image(page_session, canvas)
    assert count_pixels(image, OLD_COLOR) == 0
    assert count_pixels(image, NEW_COLOR) == pytest.approx(shown, rel=0.02)


@pytest.mark.usefixtures("solara_test")
def test_a_tile_of_a_runner_that_the_layer_dropped_shows_no_error(
    page_session,
    tmp_path,
):
    page_session.evaluate(HOLD_READ_BACK)
    path = write_geotiff(tmp_path / "gradient.tif", gradient(3, 256, np.uint8))
    source = TwoArraySource(open_source(path)._geotiff)
    red, green, blue = source
    layer = RasterLayer(source, render=rx.rgb(red, green, blue))

    # The first tiles wait at the end of their read back.
    page_session.evaluate("() => { window.__holdReadBack = true; }")
    show(page_session, layer)
    page_session.wait_for_function("() => window.__heldReadBacks() > 0")
    page_session.wait_for_timeout(500)
    page_session.evaluate("() => { window.__holdReadBack = false; }")

    # Their loads end when the layer destroys their runner, before deck.gl aborts
    # them, so each one throws the error of a destroyed runner.
    page_session.evaluate(
        """(id) => {
          const runner = window.__lonboardTileRunners.get(id);
          const destroy = runner.destroy.bind(runner);
          runner.destroy = () => {
            destroy();
            window.__released = window.__releaseReadBacks();
          };
        }""",
        layer.model_id,
    )
    layer.render = image_of(NEW_COLOR)
    page_session.wait_for_function("() => window.__released > 0", timeout=10_000)
    page_session.wait_for_timeout(500)

    assert layer._error_output.outputs == ()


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
    requests = count_requests(layer)
    slider = FloatSlider(value=100.0, min=0.0, max=255.0)
    jsdlink((slider, "value"), (layer.parameter(threshold), "value"))
    show(page_session, layer)
    tiles = wait_for_tiles(page_session, layer)
    passes = counters(page_session, layer)["passes"]
    slider.value = 150.0
    passes = wait_for_passes(page_session, layer, passes + 1)["passes"]
    requested = len(requests)

    # `gain` comes first, so `threshold` has another slot in the new expression.
    gain = rx.param(1.0)
    layer.render = rx.rgb(
        (red * gain).astype("uint32"),
        rx.where(green > threshold, green, 0),
        blue,
    )
    passes = wait_for_passes(page_session, layer, passes + 1)["passes"]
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
    assert len(requests) == requested


def first_threshold_colors(
    data: NDArray[np.uint8],
    threshold: float,
) -> NDArray[np.uint8]:
    """Return the colors of the first expression of the slider tests."""
    red, green, blue = data
    alpha = np.full_like(red, 255)
    return np.stack([np.where(red > threshold, red, 0), green, blue, alpha], axis=-1)


@pytest.mark.usefixtures("solara_test")
def test_a_slider_that_moves_while_the_page_makes_the_pipeline_moves_the_old_shader(
    page_session,
    tmp_path,
):
    page_session.evaluate(SLOW_NEXT_PIPELINE)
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
    tiles = wait_for_tiles(page_session, layer)
    passes = counters(page_session, layer)["passes"]

    # The pipeline of the new expression is ready 3 s after the change. In the new
    # expression, `gain` comes first, so `threshold` has another slot.
    page_session.evaluate("() => { window.__slowPipeline = true; }")
    gain = rx.param(1.0)
    layer.render = rx.rgb(
        (red * gain).astype("uint32"),
        rx.where(green > threshold, green, 0),
        blue,
    )
    page_session.wait_for_timeout(300)
    slider.value = 180.0
    passes = wait_for_passes(page_session, layer, passes + 1)["passes"]

    # The old shader takes the value in its own slot, and the new one takes it too.
    old_colors = check_colors(
        page_session,
        layer,
        source,
        lambda data: first_threshold_colors(data, 180.0),
    )
    wait_for_passes(page_session, layer, passes + 1)
    new_colors = check_colors(
        page_session,
        layer,
        source,
        lambda data: threshold_colors(data, 180.0),
    )

    assert (old_colors, new_colors) == (tiles, tiles)
    assert layer._error_output.outputs == ()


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
    tiles = wait_for_tiles(page_session, layer)
    passes = counters(page_session, layer)["passes"]

    layer.render = rx.rgb(blue, red, green)
    before = wait_for_passes(page_session, layer, passes + 1)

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
    """Return the count of the texts on the map of a layer that have `text`."""
    return sum(text in output["text"] for output in layer._error_output.outputs)


@pytest.mark.usefixtures("solara_test")
def test_a_shader_that_webgpu_refuses_draws_nothing_until_the_next_one(
    page_session,
    tmp_path,
):
    source = gradient_source(tmp_path)
    red, green, blue = source
    layer = RasterLayer(source, render=solid(source, OLD_COLOR))
    requests = count_requests(layer)
    _, canvas = show(page_session, layer)
    tiles = wait_for_tiles(page_session, layer)
    requested = len(requests)
    assert count_pixels(canvas_image(page_session, canvas), OLD_COLOR) > 0

    # raster-expr makes no shader that WebGPU refuses, so the test sends one, as a
    # new value of `render` does.
    with layer.hold_sync():
        layer._shader = refused_shader(layer)
        layer._render_version += 1

    assert REFUSED in wait_for_error(page_session, layer, REFUSED)
    page_session.wait_for_timeout(500)
    assert count_pixels(canvas_image(page_session, canvas), OLD_COLOR) == 0

    # The page has the arrays of each tile, so the next shader needs no request.
    layer.render = rx.rgb(blue, red, green)
    assert wait_for_tiles(page_session, layer) == tiles
    assert check_colors(page_session, layer, source, permuted_color) == tiles
    assert len(requests) == requested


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
    passes = counters(page_session, layer)["passes"]
    layer.render = rx.rgb(blue, red, green)
    wait_for_passes(page_session, layer, passes + 1)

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
        _tileset=AffineTileset.from_tms(morecantile.tms.get("WebMercatorQuad")),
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


def render_of_kind(source: COGSource, kind: str, color: tuple[int, int, int]) -> Any:
    """Return a value of `render` of `kind` that draws each pixel of `source` in `color`."""
    match kind:
        # A color of raster-expr, which the GPU draws.
        case "color":
            return solid(source, color)
        # A callback, which renders an image of each tile in Python.
        case "callback":

            def render(tile: Tile) -> EncodedImage:
                size = (tile.array.width, tile.array.height)
                return EncodedImage(data=solid_png(color, size), media_type="image/png")

            return render
        # A kind that this test file does not have.
        case _:
            raise ValueError(kind)


@pytest.mark.usefixtures("solara_test")
def test_a_new_value_of_the_other_kind_draws_on_the_map(page_session, tmp_path):
    """A color after a callback draws, and so does a callback after a color.

    The two changes are in one test, because each one needs only the page of the
    other.
    """
    source = gradient_source(tmp_path)
    layer = RasterLayer(source, render=render_of_kind(source, "callback", OLD_COLOR))
    _, canvas = show(page_session, layer)
    assert color_matches(wait_for_center(page_session, canvas, OLD_COLOR), OLD_COLOR)

    # A color after a callback: the page makes its runner, and reads the tiles again.
    layer.render = render_of_kind(source, "color", NEW_COLOR)

    assert color_matches(wait_for_center(page_session, canvas, NEW_COLOR), NEW_COLOR)
    assert count_pixels(canvas_image(page_session, canvas), OLD_COLOR) == 0

    # A callback after a color: the page frees its runner.
    layer.render = render_of_kind(source, "callback", OLD_COLOR)

    assert color_matches(wait_for_center(page_session, canvas, OLD_COLOR), OLD_COLOR)
    assert count_pixels(canvas_image(page_session, canvas), NEW_COLOR) == 0

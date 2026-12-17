"""A slider moves a parameter of the expression of a RasterLayer, in the browser."""

from __future__ import annotations

import base64
from typing import TYPE_CHECKING, Any

import numpy as np
import pytest
import raster_expr as rx
from ipywidgets import Checkbox, FloatSlider, IntSlider, jsdlink
from test_raster_expression import (
    DEVICE_LOST,
    EDGE_IMAGE_SIZE,
    LOSE_DEVICE,
    PIXEL_ZOOM,
    READ_TEXTURES,
    VIEW_STATE,
    canvas_image,
    color_matches,
    count_requests,
    fetch,
    offset_on_map,
    open_source,
    show,
    true_color_layer,
    wait_for_error,
    wait_for_tiles,
)
from test_utils import setup_map_widget

from lonboard import Map, RasterLayer
from tests.geotiff_files import gradient, pixel_names, write_geotiff

if TYPE_CHECKING:
    from collections.abc import Callable

    from async_geotiff import Tile
    from numpy.typing import NDArray
    from PIL import Image
    from playwright.sync_api import Page

    from lonboard.raster import COGSource

# The counters of the runner of a layer, its count of tiles, and whether a loop of
# passes runs.
COUNTERS = """
(id) => {
  const runner = window.__lonboardTileRunners.get(id);
  return { ...runner.counters, tiles: runner.tileCount, passing: runner.passing };
}
"""

# Keep the runner of a layer and each tile that it has, to look at them later.
KEEP_TILES = """
(id) => {
  window.__keptRunner = window.__lonboardTileRunners.get(id);
  window.__keptTiles = [...window.__keptRunner.records];
  return window.__keptTiles.length;
}
"""

# For each kept tile: whether deck.gl released it, and whether its arrays are freed
# on the GPU. A run on freed arrays fails with a validation error of WebGPU.
KEPT_TILES_FREED = """
async () => {
  const result = [];
  for (const tile of window.__keptTiles) {
    const output = window.__keptRunner.dispatch(tile.inputs);
    const error = await output.error;
    output.destroy();
    result.push({ released: tile.released, freed: error !== null });
  }
  return result;
}
"""

# The corner of the image of `EDGE_IMAGE_SIZE` pixels, at a zoom where each pixel of
# the file is about 58 pixels of the map.
CORNER_VIEW_STATE = {"longitude": 2.455, "latitude": -2.455, "zoom": PIXEL_ZOOM}


def threshold_layer(source: COGSource, threshold: rx.Parameter) -> RasterLayer:
    """Return a layer that draws the red band where it is above `threshold`."""
    red, green, blue = source
    color = rx.rgb(rx.where(red > threshold, red, 0), green, blue)
    return RasterLayer(source, render=color)


def integer_threshold_layer(
    source: COGSource,
    threshold: rx.Parameter,
) -> RasterLayer:
    """Return a layer that draws the red band where it is above an integer `threshold`."""
    red, green, blue = source
    above = red.astype(threshold.dtype) > threshold
    return RasterLayer(source, render=rx.rgb(rx.where(above, red, 0), green, blue))


def threshold_color(data: NDArray[np.uint8], threshold: float) -> NDArray[np.uint8]:
    """Return the colors of `threshold_layer` for the bands `data`, on the CPU."""
    red, green, blue = data
    alpha = np.full_like(red, 255)
    return np.stack([np.where(red > threshold, red, 0), green, blue, alpha], axis=-1)


def counters(page_session: Page, layer: RasterLayer) -> dict[str, Any]:
    return page_session.evaluate(COUNTERS, layer.model_id)


def slot_of(layer: RasterLayer, threshold: rx.Parameter) -> int:
    """Return the slot of the widget of a parameter in the shader of a layer."""
    widget = layer.parameter(threshold)
    [slot] = [slot for slot, other in layer._parameters.items() if other is widget]
    return slot


def wait_for_passes(
    page_session: Page,
    layer: RasterLayer,
    passes: int,
) -> dict[str, Any]:
    """Wait until the runner of a layer ran `passes` passes and runs none.

    Return its counters, after the map has drawn the colors of the last pass.
    """
    current = counters(page_session, layer)
    for _ in range(80):
        if current["passes"] >= passes and not current["passing"]:
            break
        page_session.wait_for_timeout(100)
        current = counters(page_session, layer)

    page_session.wait_for_timeout(500)
    return current


def check_textures(
    page_session: Page,
    layer: RasterLayer,
    source: COGSource,
    threshold: float,
) -> int:
    """Check that the textures of each tile have the colors at `threshold`.

    Return the number of tiles.
    """
    return check_colors(
        page_session,
        layer,
        source,
        lambda data: threshold_color(data, threshold),
    )


def check_colors(
    page_session: Page,
    layer: RasterLayer,
    source: COGSource,
    color_of: Callable[[NDArray[np.uint8]], NDArray[np.uint8]],
) -> int:
    """Check that the textures of each tile have the colors of its bands.

    `color_of` gives the colors of the bands of a tile. Return the number of tiles.
    """
    tiles = page_session.evaluate(READ_TEXTURES, layer.model_id)
    for tile in tiles:
        fetched: Tile = fetch(source, tile["x"], tile["y"], tile["z"])
        expected = color_of(fetched.array.data)
        drawn = np.frombuffer(base64.b64decode(tile["color"]), np.uint8)
        np.testing.assert_array_equal(drawn.reshape(expected.shape), expected)
    return len(tiles)


def wrong_pixels(
    image: Image.Image,
    data: NDArray[np.uint8],
    threshold: float,
) -> tuple[int, list[Any]]:
    """Compare the screen near the corner of the image with the colors at `threshold`.

    Return the number of pixels of the file on the screen, and each wrong one.
    """
    expected = threshold_color(data, threshold)
    checked, wrong = 0, []
    for row in range(238, EDGE_IMAGE_SIZE):
        for column in range(238, EDGE_IMAGE_SIZE):
            dx, dy = offset_on_map(column + 0.5, row + 0.5, CORNER_VIEW_STATE)
            x, y = image.width / 2 + dx, image.height / 2 + dy
            if not (0 <= x < image.width and 0 <= y < image.height):
                continue

            checked += 1
            drawn = image.getpixel((x, y))
            assert isinstance(drawn, tuple)
            color = tuple(int(value) for value in expected[row, column, :3])
            if not color_matches(drawn, color):
                wrong.append(((row, column), drawn, color))
    return checked, wrong


@pytest.mark.usefixtures("solara_test")
def test_a_slider_moves_the_threshold_on_the_map(page_session, tmp_path):
    data = pixel_names(EDGE_IMAGE_SIZE)
    source = open_source(write_geotiff(tmp_path / "pixel_names.tif", data))
    threshold = rx.param(240.0)
    layer = threshold_layer(source, threshold)
    slider = FloatSlider(value=240.0, min=230.0, max=250.0, step=0.5)
    jsdlink((slider, "value"), (layer.parameter(threshold), "value"))
    _, canvas = show(page_session, layer, CORNER_VIEW_STATE)
    assert wait_for_tiles(page_session, layer) > 0
    checked, wrong = wrong_pixels(canvas_image(page_session, canvas), data, 240.0)
    assert (checked > 50, wrong) == (True, [])
    passes = counters(page_session, layer)["passes"]

    # The columns 241 to 244 of the file draw their red band at 240, and not at 244.5.
    slider.value = 244.5
    wait_for_passes(page_session, layer, passes + 1)

    checked, wrong = wrong_pixels(canvas_image(page_session, canvas), data, 244.5)
    assert (checked > 50, wrong[:10]) == (True, [])


@pytest.mark.usefixtures("solara_test")
def test_a_move_runs_each_tile_once_with_no_upload_and_no_tile_request(
    page_session,
    tmp_path,
):
    path = write_geotiff(tmp_path / "gradient.tif", gradient(3, 256, np.uint8))
    source = open_source(path)
    threshold = rx.param(100.0)
    layer = threshold_layer(source, threshold)
    requests = count_requests(layer)
    shaders = []
    layer.observe(shaders.append, "_shader")
    slider = FloatSlider(value=100.0, min=0.0, max=255.0)
    jsdlink((slider, "value"), (layer.parameter(threshold), "value"))
    show(page_session, layer)
    assert wait_for_tiles(page_session, layer) >= 16
    page_session.evaluate(KEEP_TILES, layer.model_id)
    before = counters(page_session, layer)
    requested = len(requests)

    slider.value = 180.0
    after = wait_for_passes(page_session, layer, before["passes"] + 1)

    assert after["dispatches"] - before["dispatches"] == after["tiles"]
    assert (after["uploads"], after["pipelines"]) == (before["uploads"], 1)
    assert page_session.evaluate(
        "(id) => window.__lonboardTileRunners.get(id) === window.__keptRunner",
        layer.model_id,
    )
    assert (len(requests), shaders) == (requested, [])
    assert check_textures(page_session, layer, source, 180.0) == after["tiles"]


# The count of the textures of emptied tiles that the runner keeps until deck.gl
# draws them no more.
CLEARED_TEXTURES = "(id) => window.__lonboardTileRunners.get(id).cleared.length"


@pytest.mark.usefixtures("solara_test")
def test_a_move_runs_only_the_tiles_in_view_and_a_hidden_tile_when_it_comes_back(
    page_session,
    tmp_path,
):
    path = write_geotiff(tmp_path / "gradient.tif", gradient(3, 256, np.uint8))
    source = open_source(path)
    threshold = rx.param(100.0)
    layer = threshold_layer(source, threshold)
    requests = count_requests(layer)
    # The map shows the 4 tiles of the middle level, and then the 16 of the finest.
    m, _ = show(page_session, layer, {**VIEW_STATE, "zoom": 6})
    hidden = wait_for_tiles(page_session, layer)
    m.set_view_state(zoom=7)
    page_session.wait_for_timeout(1000)
    assert wait_for_tiles(page_session, layer) == hidden + 16
    before = counters(page_session, layer)
    requested = len(requests)

    layer.parameter(threshold).value = 180.0
    after = wait_for_passes(page_session, layer, before["passes"] + 1)
    assert after["dispatches"] - before["dispatches"] == 16
    # The runner keeps no texture of the hidden tiles, which are empty now.
    assert page_session.evaluate(CLEARED_TEXTURES, layer.model_id) == 0

    m.set_view_state(zoom=6)
    page_session.wait_for_timeout(1000)
    assert wait_for_tiles(page_session, layer) == hidden + 16
    assert check_textures(page_session, layer, source, 180.0) == hidden + 16
    assert len(requests) == requested


@pytest.mark.usefixtures("solara_test")
def test_a_move_keeps_a_tile_of_the_view_that_deck_gl_has_not_drawn_yet(
    page_session,
    tmp_path,
):
    path = write_geotiff(tmp_path / "gradient.tif", gradient(3, 256, np.uint8))
    threshold = rx.param(100.0)
    layer = threshold_layer(open_source(path), threshold)
    show(page_session, layer)
    assert wait_for_tiles(page_session, layer) > 0

    # deck.gl sets `isVisible` at its next update, so a tile that has just loaded
    # is selected and not visible. The value changes before that update.
    result = page_session.evaluate(
        """async ([id, slot]) => {
          const runner = window.__lonboardTileRunners.get(id);
          const [record] = runner.records;
          record.tile = {
            isVisible: false,
            isSelected: true,
            parent: null,
            content: record,
            setNeedsReload: () => {},
          };
          runner.setParameter(slot, 180);
          while (runner.passing) {
            await new Promise((resolve) => setTimeout(resolve, 20));
          }
          return { released: record.released, isNew: record.shown === runner.generation };
        }""",
        [layer.model_id, slot_of(layer, threshold)],
    )

    assert result == {"released": False, "isNew": True}


@pytest.mark.usefixtures("solara_test")
def test_a_pass_draws_the_newest_value_and_skips_the_values_between(
    page_session,
    tmp_path,
):
    path = write_geotiff(tmp_path / "gradient.tif", gradient(3, 256, np.uint8))
    source = open_source(path)
    threshold = rx.param(100.0)
    layer = threshold_layer(source, threshold)
    slot = slot_of(layer, threshold)
    show(page_session, layer)
    assert wait_for_tiles(page_session, layer) > 0
    before = counters(page_session, layer)

    # 20 values in one task of the page: the first one starts a pass, and the others
    # wait for it. The next pass takes the last one.
    page_session.evaluate(
        """([id, slot]) => {
          const runner = window.__lonboardTileRunners.get(id);
          for (let value = 101; value <= 120; value++) {
            runner.setParameter(slot, value);
          }
        }""",
        [layer.model_id, slot],
    )
    after = wait_for_passes(page_session, layer, before["passes"] + 2)

    assert after["passes"] - before["passes"] == 2
    assert after["dispatches"] - before["dispatches"] == 2 * after["tiles"]
    assert check_textures(page_session, layer, source, 120.0) == after["tiles"]


@pytest.mark.usefixtures("solara_test")
def test_a_value_set_before_the_map_shows_draws_the_first_tiles(page_session, tmp_path):
    path = write_geotiff(tmp_path / "gradient.tif", gradient(3, 256, np.uint8))
    source = open_source(path)
    threshold = rx.param(100.0)
    layer = threshold_layer(source, threshold)
    layer.parameter(threshold).value = 180.0

    show(page_session, layer)
    tiles = wait_for_tiles(page_session, layer)

    assert counters(page_session, layer)["passes"] == 0
    assert check_textures(page_session, layer, source, 180.0) == tiles


@pytest.mark.usefixtures("solara_test")
def test_a_widget_made_after_the_map_shows_moves_the_map(page_session, tmp_path):
    path = write_geotiff(tmp_path / "gradient.tif", gradient(3, 256, np.uint8))
    source = open_source(path)
    threshold = rx.param(100.0)
    layer = threshold_layer(source, threshold)
    show(page_session, layer)
    assert wait_for_tiles(page_session, layer) > 0
    passes = counters(page_session, layer)["passes"]

    layer.parameter(threshold).value = 180.0
    after = wait_for_passes(page_session, layer, passes + 1)

    assert check_textures(page_session, layer, source, 180.0) == after["tiles"]


@pytest.mark.usefixtures("solara_test")
def test_the_value_that_a_parameter_has_runs_nothing(page_session, tmp_path):
    path = write_geotiff(tmp_path / "gradient.tif", gradient(3, 256, np.uint8))
    threshold = rx.param(100.0)
    layer = threshold_layer(open_source(path), threshold)
    slot = slot_of(layer, threshold)
    show(page_session, layer)
    assert wait_for_tiles(page_session, layer) > 0
    before = counters(page_session, layer)

    page_session.evaluate(
        "([id, slot]) => window.__lonboardTileRunners.get(id).setParameter(slot, 100)",
        [layer.model_id, slot],
    )
    page_session.wait_for_timeout(500)

    assert counters(page_session, layer) == before


@pytest.mark.usefixtures("solara_test")
def test_the_arrays_of_a_load_that_aborts_are_freed(page_session, tmp_path):
    path = write_geotiff(tmp_path / "gradient.tif", gradient(3, 256, np.uint8))
    layer = true_color_layer(open_source(path))
    show(page_session, layer)
    assert wait_for_tiles(page_session, layer) > 0

    # A tile of 4 by 4 pixels whose signal aborts after its upload and its run.
    load = page_session.evaluate(
        """async (id) => {
          const runner = window.__lonboardTileRunners.get(id);
          const before = runner.counters.inputsOnGpu;
          const [input] = runner.program.pipeline.inputs;
          const data = new Uint8Array(4 * 4 * 3);
          const tile = {
            width: 4,
            height: 4,
            arrays: new Map([[input.name, { data, axes: input.axes }]]),
            masks: new Map(),
          };
          const controller = new AbortController();
          controller.abort();
          const index = { x: 0, y: 0, z: 0 };
          let error = null;
          try {
            await runner.loadTile(tile, { device: null, index, signal: controller.signal });
          } catch (thrown) {
            error = thrown.name;
          }
          return { error, freed: runner.counters.inputsOnGpu === before };
        }""",
        layer.model_id,
    )

    assert load == {"error": "AbortError", "freed": True}


@pytest.mark.usefixtures("solara_test")
def test_a_tile_that_loads_during_a_change_appears_with_the_colors_of_the_map(
    page_session,
    tmp_path,
):
    path = write_geotiff(tmp_path / "gradient.tif", gradient(3, 256, np.uint8))
    threshold = rx.param(100.0)
    layer = threshold_layer(open_source(path), threshold)
    show(page_session, layer)
    assert wait_for_tiles(page_session, layer) > 0

    # The map must not be a mix of old and new colors. So a tile of 4 by 4 pixels
    # that ran with a new value waits for the pass of the other tiles, and one that
    # ran with an old value runs again.
    result = page_session.evaluate(
        """async ([id, slot]) => {
          const runner = window.__lonboardTileRunners.get(id);
          const [input] = runner.program.pipeline.inputs;
          const data = new Uint8Array(4 * 4 * 3);
          const load = () =>
            runner.loadTile(
              {
                width: 4,
                height: 4,
                arrays: new Map([[input.name, { data, axes: input.axes }]]),
                masks: new Map(),
              },
              { device: window.__deck.device, index: { x: 0, y: 0, z: 0 } },
            );
          const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
          // Hold the end of each call of a method of the runner.
          const hold = (name) => {
            const method = runner[name].bind(runner);
            let open;
            const gate = new Promise((resolve) => { open = resolve; });
            runner[name] = async (...args) => {
              const result = await method(...args);
              await gate;
              return result;
            };
            return () => { delete runner[name]; open(); };
          };
          const oneGeneration = () =>
            new Set([...runner.records].map((record) => record.shown)).size === 1;

          // The tile runs with the new value before the pass of the others ends.
          const endPass = hold("readBack");
          runner.setParameter(slot, 180);
          let loaded = false;
          const early = load().then(() => { loaded = true; });
          await sleep(500);
          const waits = !loaded;
          endPass();
          await early;
          const afterEarly = oneGeneration();

          // The tile runs with the old value, and the others change meanwhile.
          const endRun = hold("run");
          const late = load();
          const { passes } = runner.counters;
          runner.setParameter(slot, 120);
          while (runner.counters.passes === passes) {
            await sleep(20);
          }
          endRun();
          await late;
          return { waits, afterEarly, afterLate: oneGeneration() };
        }""",
        [layer.model_id, slot_of(layer, threshold)],
    )

    assert result == {"waits": True, "afterEarly": True, "afterLate": True}


@pytest.mark.usefixtures("solara_test")
def test_the_arrays_of_a_tile_that_the_map_drops_are_freed(page_session, tmp_path):
    path = write_geotiff(tmp_path / "gradient.tif", gradient(3, 256, np.uint8))
    layer = true_color_layer(open_source(path), max_cache_size=4)
    m, _ = show(page_session, layer)
    assert wait_for_tiles(page_session, layer) == 16
    page_session.evaluate(KEEP_TILES, layer.model_id)

    # At zoom 6, after zoom 3, the map drops the 16 tiles of the finest level.
    m.set_view_state(zoom=3)
    page_session.wait_for_timeout(2000)
    m.set_view_state(zoom=6)
    page_session.wait_for_timeout(3000)

    tiles = page_session.evaluate(KEPT_TILES_FREED)
    assert sum(tile["released"] for tile in tiles) >= 11
    assert [tile["freed"] for tile in tiles] == [tile["released"] for tile in tiles]


@pytest.mark.usefixtures("solara_test")
def test_the_arrays_of_each_tile_of_a_layer_that_leaves_the_map_are_freed(
    page_session,
    tmp_path,
):
    path = write_geotiff(tmp_path / "gradient.tif", gradient(3, 256, np.uint8))
    layer = true_color_layer(open_source(path))
    m, _ = show(page_session, layer)
    assert wait_for_tiles(page_session, layer) > 0
    kept = page_session.evaluate(KEEP_TILES, layer.model_id)

    m.layers = ()
    page_session.wait_for_timeout(2000)

    tiles = page_session.evaluate(KEPT_TILES_FREED)
    assert tiles == [{"released": True, "freed": True}] * kept


@pytest.mark.usefixtures("solara_test")
def test_a_move_after_a_lost_device_runs_nothing(page_session, tmp_path):
    path = write_geotiff(tmp_path / "gradient.tif", gradient(3, 256, np.uint8))
    threshold = rx.param(100.0)
    layer = threshold_layer(open_source(path), threshold)
    slider = FloatSlider(value=100.0, min=0.0, max=255.0)
    jsdlink((slider, "value"), (layer.parameter(threshold), "value"))
    show(page_session, layer)
    assert wait_for_tiles(page_session, layer) > 0
    page_session.evaluate(LOSE_DEVICE, layer.model_id)
    wait_for_error(page_session, layer, DEVICE_LOST)
    before = counters(page_session, layer)

    slider.value = 180.0
    page_session.wait_for_timeout(1500)

    assert counters(page_session, layer)["dispatches"] == before["dispatches"]
    [text] = [output["text"] for output in layer._error_output.outputs]
    assert DEVICE_LOST in text


@pytest.mark.usefixtures("solara_test")
def test_a_slider_moved_in_the_page_moves_the_map(page_session, tmp_path):
    from IPython.display import display

    path = write_geotiff(tmp_path / "gradient.tif", gradient(3, 256, np.uint8))
    source = open_source(path)
    threshold = rx.param(100.0)
    layer = threshold_layer(source, threshold)
    widget = layer.parameter(threshold)
    slider = FloatSlider(value=100.0, min=0.0, max=255.0, step=10.0)
    jsdlink((slider, "value"), (widget, "value"))
    display(slider)
    show(page_session, layer)
    assert wait_for_tiles(page_session, layer) > 0
    before = counters(page_session, layer)

    # Two steps of the slider, with the keys of the page.
    handle = page_session.locator(".noUi-handle").first
    handle.focus()
    handle.press("ArrowRight")
    handle.press("ArrowRight")
    after = wait_for_passes(page_session, layer, before["passes"] + 1)

    assert check_textures(page_session, layer, source, 120.0) == after["tiles"]
    # The slider adds its steps in floats, so its value can be 119.99999999999999.
    assert (slider.value, widget.value) == pytest.approx((120.0, 120.0))


@pytest.mark.usefixtures("solara_test")
def test_an_int_slider_moves_an_integer_parameter(page_session, tmp_path):
    path = write_geotiff(tmp_path / "gradient.tif", gradient(3, 256, np.uint8))
    source = open_source(path)
    threshold = rx.param(100)
    layer = integer_threshold_layer(source, threshold)
    slider = IntSlider(value=100, min=0, max=255)
    jsdlink((slider, "value"), (layer.parameter(threshold), "value"))
    show(page_session, layer)
    assert wait_for_tiles(page_session, layer) > 0
    passes = counters(page_session, layer)["passes"]

    slider.value = 180
    after = wait_for_passes(page_session, layer, passes + 1)

    assert check_textures(page_session, layer, source, 180) == after["tiles"]


@pytest.mark.usefixtures("solara_test")
def test_a_checkbox_moves_a_bool_parameter(page_session, tmp_path):
    path = write_geotiff(tmp_path / "gradient.tif", gradient(3, 256, np.uint8))
    source = open_source(path)
    red, green, blue = source
    show_red = rx.param(True)
    color = rx.rgb(rx.where(show_red, red, 0), green, blue)
    layer = RasterLayer(source, render=color)
    checkbox = Checkbox(value=True)
    jsdlink((checkbox, "value"), (layer.parameter(show_red), "value"))
    show(page_session, layer)
    assert wait_for_tiles(page_session, layer) > 0
    passes = counters(page_session, layer)["passes"]

    checkbox.value = False
    after = wait_for_passes(page_session, layer, passes + 1)

    # No red band is above 255, so this is the color with no red.
    assert check_textures(page_session, layer, source, 255) == after["tiles"]


@pytest.mark.usefixtures("solara_test")
def test_a_value_that_a_parameter_cannot_take_shows_its_error(page_session, tmp_path):
    path = write_geotiff(tmp_path / "gradient.tif", gradient(3, 256, np.uint8))
    source = open_source(path)
    threshold = rx.param(100)
    layer = integer_threshold_layer(source, threshold)
    widget = layer.parameter(threshold)
    slider = FloatSlider(value=100.0, min=0.0, max=255.0)
    jsdlink((slider, "value"), (widget, "value"))
    show(page_session, layer)
    assert wait_for_tiles(page_session, layer) > 0
    before = counters(page_session, layer)

    slider.value = 150.5
    shown = wait_for_error(page_session, layer, "RangeError")

    assert "RangeError" in shown
    assert counters(page_session, layer)["passes"] == before["passes"]
    assert check_textures(page_session, layer, source, 100) == before["tiles"]
    # The widget in Python refuses the value, and keeps the one before it.
    assert widget.value == 100


@pytest.mark.usefixtures("solara_test")
def test_one_slider_moves_a_parameter_of_two_layers(page_session, tmp_path):
    path = write_geotiff(tmp_path / "gradient.tif", gradient(3, 256, np.uint8))
    threshold = rx.param(100.0)
    first_source = open_source(path)
    first = threshold_layer(first_source, threshold)
    # The second expression uses `gain` first, so `threshold` has another slot.
    second_source = open_source(path)
    gain = rx.param(1.0)
    red, green, blue = second_source
    color = rx.rgb(
        (red * gain).astype("uint32"),
        rx.where(green > threshold, green, 0),
        blue,
    )
    second = RasterLayer(second_source, render=color)
    slider = FloatSlider(value=100.0, min=0.0, max=255.0)
    for layer in (first, second):
        jsdlink((slider, "value"), (layer.parameter(threshold), "value"))
    assert slot_of(first, threshold) != slot_of(second, threshold)
    m = Map([first, second], view_state=VIEW_STATE)
    m.basemap = None
    setup_map_widget(page_session, m)
    assert wait_for_tiles(page_session, first) > 0
    assert wait_for_tiles(page_session, second) > 0
    first_passes = counters(page_session, first)["passes"]
    second_passes = counters(page_session, second)["passes"]

    slider.value = 180.0
    first_after = wait_for_passes(page_session, first, first_passes + 1)
    second_after = wait_for_passes(page_session, second, second_passes + 1)

    def second_color(data: NDArray[np.uint8]) -> NDArray[np.uint8]:
        red, green, blue = data
        alpha = np.full_like(red, 255)
        return np.stack([red, np.where(green > 180.0, green, 0), blue, alpha], axis=-1)

    assert (
        check_textures(page_session, first, first_source, 180.0) == first_after["tiles"]
    )
    assert (
        check_colors(page_session, second, second_source, second_color)
        == (second_after["tiles"])
    )

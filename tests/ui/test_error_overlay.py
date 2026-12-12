"""The errors of a map, which show over the map."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from IPython.display import display
from playwright.sync_api import expect

from lonboard import Map
from lonboard.controls import FullscreenControl, NavigationControl, ScaleControl

if TYPE_CHECKING:
    from playwright.sync_api import FloatRect, Locator, Page

    from lonboard.layer import BaseLayer

# The text that Python writes for a render callback that raises.
TRACEBACK = """\
Error handling tile request for input {'index': {'x': 0, 'y': 0, 'z': 0}}
: Traceback (most recent call last):
  File "render.py", line 3, in render
    return tile.array.data[7]
IndexError: index 7 is out of bounds for axis 0 with size 4
"""

# The last line of `TRACEBACK`.
EXCEPTION = "IndexError: index 7 is out of bounds for axis 0 with size 4"


def show(page_session: Page, layer: BaseLayer) -> Locator:
    """Show a map of the layer, and return its element."""
    m = Map(layer, basemap=None)
    display(m)
    page_session.locator("canvas").first.wait_for()
    return page_session.locator("div.lonboard")


def wait_for_no_outputs(page_session: Page, layer: BaseLayer) -> None:
    """Wait until the `Output` widget of the errors of a layer is empty in Python."""
    for _ in range(40):
        if layer._error_output.outputs == ():
            return
        page_session.wait_for_timeout(250)


@pytest.mark.usefixtures("solara_test")
def test_an_error_shows_the_last_line_of_its_traceback(page_session, sample_layer):
    map_element = show(page_session, sample_layer)
    sample_layer._error_output.append_stderr(TRACEBACK)

    expect(map_element.get_by_role("alert")).to_contain_text(EXCEPTION)


@pytest.mark.usefixtures("solara_test")
def test_the_alert_counts_the_errors(page_session, sample_layer):
    map_element = show(page_session, sample_layer)
    sample_layer._error_output.append_stderr(TRACEBACK)
    sample_layer._error_output.append_stderr(TRACEBACK)

    expect(map_element.get_by_role("alert")).to_contain_text("2 errors")


@pytest.mark.usefixtures("solara_test")
def test_the_details_show_the_whole_text_of_each_error(page_session, sample_layer):
    map_element = show(page_session, sample_layer)
    sample_layer._error_output.append_stderr(TRACEBACK)
    map_element.get_by_role("button", name="Show details").click()

    expect(map_element.get_by_role("alert")).to_contain_text('File "render.py", line 3')


@pytest.mark.usefixtures("solara_test")
def test_a_collapsed_alert_leaves_a_button_with_the_count(page_session, sample_layer):
    map_element = show(page_session, sample_layer)
    sample_layer._error_output.append_stderr(TRACEBACK)
    map_element.get_by_role("button", name="Collapse").click()
    sample_layer._error_output.append_stderr(TRACEBACK)

    expect(map_element.get_by_role("button", name="2 errors")).to_be_visible()


@pytest.mark.usefixtures("solara_test")
def test_a_new_error_does_not_open_a_collapsed_alert(page_session, sample_layer):
    map_element = show(page_session, sample_layer)
    sample_layer._error_output.append_stderr(TRACEBACK)
    map_element.get_by_role("button", name="Collapse").click()
    sample_layer._error_output.append_stderr(TRACEBACK)
    expect(map_element.get_by_role("button", name="2 errors")).to_be_visible()

    expect(map_element.get_by_role("alert")).to_have_count(0)


@pytest.mark.usefixtures("solara_test")
def test_copy_puts_the_whole_text_on_the_clipboard(page_session, sample_layer):
    page_session.context.grant_permissions(["clipboard-read", "clipboard-write"])
    map_element = show(page_session, sample_layer)
    sample_layer._error_output.append_stderr(TRACEBACK)
    map_element.get_by_role("button", name="Show details").click()
    map_element.get_by_role("button", name="Copy").click()
    expect(map_element.get_by_role("button", name="Copied")).to_be_visible()

    text = page_session.evaluate("() => navigator.clipboard.readText()")
    assert text == f"[{type(sample_layer).__name__}] {TRACEBACK.rstrip()}"


@pytest.mark.usefixtures("solara_test")
def test_clear_removes_the_errors_in_python(page_session, sample_layer):
    map_element = show(page_session, sample_layer)
    sample_layer._error_output.append_stderr(TRACEBACK)
    map_element.get_by_role("button", name="Show details").click()
    map_element.get_by_role("button", name="Clear").click()
    wait_for_no_outputs(page_session, sample_layer)

    assert sample_layer._error_output.outputs == ()


@pytest.mark.usefixtures("solara_test")
def test_clear_takes_the_errors_off_the_map(page_session, sample_layer):
    map_element = show(page_session, sample_layer)
    sample_layer._error_output.append_stderr(TRACEBACK)
    map_element.get_by_role("button", name="Show details").click()
    map_element.get_by_role("button", name="Clear").click()

    expect(map_element.get_by_role("alert")).to_have_count(0)


@pytest.mark.usefixtures("solara_test")
def test_a_print_shows_as_a_message(page_session, sample_layer):
    map_element = show(page_session, sample_layer)
    print("Tile 0, 0", file=sample_layer._error_output.open_stdout())

    expect(map_element.get_by_role("alert")).to_contain_text("1 message")


def overlaps(first: FloatRect, second: FloatRect) -> bool:
    """Return whether two boxes have an area in common."""
    return (
        first["x"] < second["x"] + second["width"]
        and second["x"] < first["x"] + first["width"]
        and first["y"] < second["y"] + second["height"]
        and second["y"] < first["y"] + first["height"]
    )


def contains(outer: FloatRect, inner: FloatRect) -> bool:
    """Return whether the first box holds the whole second box."""
    return (
        outer["x"] <= inner["x"]
        and inner["x"] + inner["width"] <= outer["x"] + outer["width"]
        and outer["y"] <= inner["y"]
        and inner["y"] + inner["height"] <= outer["y"] + outer["height"]
    )


def show_narrow_details(page_session: Page, layer: BaseLayer) -> Locator:
    """Show the details of an error on a map of 240 pixels of width, and return the alert."""
    # The default controls of `Map` are made at import, and a Solara page lacks their
    # models, so the map makes controls of its own.
    controls = [FullscreenControl(), NavigationControl(), ScaleControl()]
    m = Map(layer, basemap=None, controls=controls)
    m.layout.width = "240px"
    display(m)
    page_session.locator("canvas").first.wait_for()
    layer._error_output.append_stderr(TRACEBACK)
    map_element = page_session.locator("div.lonboard")
    map_element.get_by_role("button", name="Show details").click()
    alert = map_element.get_by_role("alert")
    expect(alert.get_by_role("button", name="Clear")).to_be_visible()
    return alert


@pytest.mark.usefixtures("solara_test")
def test_the_alert_of_a_narrow_map_holds_its_buttons(page_session, sample_layer):
    alert = show_narrow_details(page_session, sample_layer)
    alert_box = alert.bounding_box()
    assert alert_box is not None

    boxes = [button.bounding_box() for button in alert.get_by_role("button").all()]
    assert all(box is not None and contains(alert_box, box) for box in boxes)


@pytest.mark.usefixtures("solara_test")
def test_the_alert_of_a_narrow_map_covers_no_control(page_session, sample_layer):
    alert = show_narrow_details(page_session, sample_layer)
    alert_box = alert.bounding_box()
    assert alert_box is not None

    controls = page_session.locator(
        "div.lonboard .deck-widget, div.lonboard .maplibregl-ctrl",
    )
    assert controls.count() > 0
    boxes = [control.bounding_box() for control in controls.all()]
    assert not any(box is not None and overlaps(alert_box, box) for box in boxes)

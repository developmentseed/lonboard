"""`RasterLayer.render`: what a layer draws, which a user can set again."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

import numpy as np
import pytest
import raster_expr as rx
from async_geotiff import GeoTIFF
from obstore.store import LocalStore
from raster_expr.client import Program
from traitlets import TraitError

from lonboard import RasterLayer
from lonboard.raster import COGSource, EncodedImage
from tests.geotiff_files import gradient, write_geotiff
from tests.test_raster_source import reply_of_first_tile

if TYPE_CHECKING:
    from pathlib import Path

    from async_geotiff import Tile


def open_geotiff(path: Path) -> GeoTIFF:
    return asyncio.run(GeoTIFF.open(path.name, store=LocalStore(path.parent)))


def open_source(tmp_path: Path, name: str = "gradient.tif") -> COGSource:
    path = write_geotiff(tmp_path / name, gradient(3, 128, np.uint8))
    return COGSource(open_geotiff(path))


def threshold_color(source: COGSource, threshold: rx.Parameter) -> rx.Color:
    """Return the red band where it is above `threshold`, and the green and blue."""
    red, green, blue = source
    return rx.rgb(rx.where(red > threshold, red, 0), green, blue)


def render_nothing(tile: Tile) -> EncodedImage | None:  # noqa: ARG001
    return None


def render_image(tile: Tile) -> EncodedImage:  # noqa: ARG001
    return EncodedImage(data=b"an image", media_type="image/png")


def wrong_value(source: COGSource, other: COGSource, kind: str) -> Any:
    """Return a value of `kind` that a layer of `source` refuses."""
    match kind:
        # An expression that is not a color.
        case "expression":
            red, _, _ = source
            return red
        # A color of the arrays of another source.
        case "color of another source":
            return rx.rgb(*other)
        # A kind that this test file does not have.
        case _:
            raise ValueError(kind)


@pytest.mark.parametrize("kind", ["expression", "color of another source"])
def test_a_layer_of_a_source_refuses_a_value_at_construction_and_at_assignment(
    tmp_path,
    kind,
):
    source = open_source(tmp_path)
    value = wrong_value(source, open_source(tmp_path, "other.tif"), kind)

    with pytest.raises(TraitError) as at_construction:
        RasterLayer(source, render=value)
    layer = RasterLayer(source, render=rx.rgb(*source))
    with pytest.raises(TraitError) as at_assignment:
        layer.render = value

    assert str(at_assignment.value) == str(at_construction.value)


def test_a_layer_of_a_source_refuses_a_value_that_is_not_a_color_or_a_callback(
    tmp_path,
):
    source = open_source(tmp_path)

    with pytest.raises(TraitError, match="or a callback that renders a tile"):
        RasterLayer(source, render="viridis")


def test_a_callback_after_a_color_renders_the_next_tiles(tmp_path):
    source = open_source(tmp_path)
    layer = RasterLayer(source, render=rx.rgb(*source))
    version = layer._render_version

    layer.render = render_image
    response, buffers, _ = reply_of_first_tile(layer)
    assert (response["type"], buffers) == ("encoded-image", [b"an image"])
    assert (layer._shader, layer._render_version) == (None, version + 1)


def test_a_color_after_a_callback_sends_the_arrays_of_the_next_tiles(tmp_path):
    source = open_source(tmp_path)
    color = rx.rgb(*source)
    layer = RasterLayer(source, render=render_image)

    layer.render = color
    response, _, _ = reply_of_first_tile(layer)
    assert (response["type"], layer._shader) == (
        "arrays",
        Program(color).compile().to_json(),
    )


def test_a_widget_stays_through_a_callback_for_a_later_color(tmp_path):
    source = open_source(tmp_path)
    threshold = rx.param(100.0)
    color = threshold_color(source, threshold)
    layer = RasterLayer(source, render=color)
    widget = layer.parameter(threshold)

    layer.render = render_image
    layer.render = color
    assert layer.parameter(threshold) is widget


def test_a_layer_of_a_callback_refuses_a_color_at_construction_and_at_assignment(
    tmp_path,
):
    path = write_geotiff(tmp_path / "gradient.tif", gradient(3, 128, np.uint8))
    geotiff = open_geotiff(path)
    color = rx.rgb(*COGSource(geotiff))

    with pytest.raises(TraitError) as at_construction:
        RasterLayer.from_geotiff(geotiff, render=color)  # type: ignore[arg-type]
    layer = RasterLayer.from_geotiff(geotiff, render=render_nothing)
    with pytest.raises(TraitError) as at_assignment:
        layer.render = color

    assert str(at_assignment.value) == str(at_construction.value)
    assert "this layer draws the images of a callback" in str(at_assignment.value)


def test_render_is_the_color_that_the_layer_draws(tmp_path):
    source = open_source(tmp_path)
    first = rx.rgb(*source)
    second = threshold_color(source, rx.param(100.0))
    layer = RasterLayer(source, render=first)
    assert layer.render is first

    layer.render = second
    assert layer.render is second


def test_a_new_color_syncs_its_shader(tmp_path):
    source = open_source(tmp_path)
    layer = RasterLayer(source, render=rx.rgb(*source))
    color = threshold_color(source, rx.param(100.0))

    layer.render = color
    assert layer._shader == Program(color).compile().to_json()


def test_a_refused_value_leaves_the_layer_as_it_was(tmp_path):
    source = open_source(tmp_path)
    threshold = rx.param(100.0)
    color = threshold_color(source, threshold)
    layer = RasterLayer(source, render=color)
    widget = layer.parameter(threshold)
    before = (layer._shader, dict(layer._parameters), layer._render_version)
    changes = []
    layer.observe(changes.append, "render")

    with pytest.raises(TraitError):
        layer.render = rx.rgb(*open_source(tmp_path, "other.tif"))

    assert layer.render is color
    assert (layer._shader, layer._parameters, layer._render_version) == before
    assert layer.parameter(threshold) is widget
    assert changes == []


def test_observe_gets_the_old_and_the_new_color(tmp_path):
    source = open_source(tmp_path)
    first = rx.rgb(*source)
    second = threshold_color(source, rx.param(100.0))
    layer = RasterLayer(source, render=first)
    changes = []
    layer.observe(changes.append, "render")

    layer.render = second
    [change] = changes
    assert (change["old"], change["new"]) == (first, second)


def test_a_new_color_reaches_the_browser_in_one_message(tmp_path, monkeypatch):
    source = open_source(tmp_path)
    threshold = rx.param(100.0)
    layer = RasterLayer(source, render=threshold_color(source, threshold))
    layer.parameter(threshold)
    # The comm of a test has no kernel, so a widget sends nothing on it. This comm
    # keeps each message.
    sent = []
    monkeypatch.setattr(layer.comm, "kernel", object())
    monkeypatch.setattr(layer.comm, "send", lambda data, **_: sent.append(data))

    # `gain` comes first, so the slot of `threshold` changes with the shader.
    gain = rx.param(1.0)
    red, green, blue = source
    layer.render = rx.rgb(
        (red * gain).astype("uint32"),
        rx.where(green > threshold, green, 0),
        blue,
    )
    [message] = sent
    assert set(message["state"]) == {"_shader", "_parameters", "_render_version"}


def test_a_widget_of_a_parameter_in_both_expressions_keeps_its_value(tmp_path):
    source = open_source(tmp_path)
    threshold = rx.param(100.0)
    layer = RasterLayer(source, render=threshold_color(source, threshold))
    widget = layer.parameter(threshold)
    widget.value = 150.0

    # `gain` comes first in the new expression, so `threshold` has slot 1.
    gain = rx.param(1.0)
    red, green, blue = source
    color = rx.rgb(
        (red * gain).astype("uint32"),
        rx.where(green > threshold, green, 0),
        blue,
    )
    layer.render = color

    assert layer.parameter(threshold) is widget
    assert (layer._parameters, widget.value) == ({1: widget}, 150.0)
    assert Program(color).slot_of(threshold) == 1


def test_a_widget_of_a_parameter_that_the_new_expression_does_not_use_goes(tmp_path):
    source = open_source(tmp_path)
    threshold = rx.param(100.0)
    layer = RasterLayer(source, render=threshold_color(source, threshold))
    layer.parameter(threshold)

    layer.render = rx.rgb(*source)
    assert layer._parameters == {}
    with pytest.raises(ValueError, match="does not read this parameter"):
        layer.parameter(threshold)


def test_a_new_callback_renders_the_next_tiles(tmp_path):
    path = write_geotiff(tmp_path / "gradient.tif", gradient(3, 128, np.uint8))
    layer = RasterLayer.from_geotiff(open_geotiff(path), render=render_nothing)
    version = layer._render_version

    layer.render = render_image
    response, buffers, _ = reply_of_first_tile(layer)
    assert (response["type"], buffers) == ("encoded-image", [b"an image"])
    assert (layer.render, layer._render_version) == (render_image, version + 1)


def test_a_new_callback_of_a_layer_of_a_source_renders_the_next_tiles(tmp_path):
    layer = RasterLayer(open_source(tmp_path), render=render_nothing)

    layer.render = render_image
    response, buffers, _ = reply_of_first_tile(layer)
    assert (response["type"], buffers) == ("encoded-image", [b"an image"])

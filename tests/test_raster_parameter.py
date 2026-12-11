from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING

import numpy as np
import pytest
import raster_expr as rx
from traitlets import TraitError

from lonboard import RasterLayer
from lonboard.raster import COGSource, EncodedImage
from tests.geotiff_files import gradient, write_geotiff

if TYPE_CHECKING:
    from pathlib import Path

    from async_geotiff import Tile


def open_source(path: Path) -> COGSource:
    from async_geotiff import GeoTIFF
    from obstore.store import LocalStore

    geotiff = asyncio.run(GeoTIFF.open(path.name, store=LocalStore(path.parent)))
    return COGSource(geotiff)


def threshold_layer(tmp_path: Path, threshold: rx.Parameter) -> RasterLayer:
    """Return a layer that draws the red band where it is above `threshold`."""
    path = write_geotiff(tmp_path / "gradient.tif", gradient(3, 128, np.uint8))
    source = open_source(path)
    red, green, blue = source
    color = rx.rgb(rx.where(red > threshold, red, 0), green, blue)
    return RasterLayer(source, render_tile=color)


def test_a_parameter_that_the_expression_does_not_use_raises(tmp_path):
    layer = threshold_layer(tmp_path, rx.param(100.0))

    with pytest.raises(ValueError, match="does not read this parameter"):
        layer.parameter(rx.param(100.0))


def test_a_parameter_has_one_widget(tmp_path):
    threshold = rx.param(100.0)
    layer = threshold_layer(tmp_path, threshold)

    assert layer.parameter(threshold) is layer.parameter(threshold)
    assert len(layer._parameters) == 1


def test_the_widget_has_the_slot_and_the_default_of_the_parameter(tmp_path):
    gain = rx.param(2.0)
    threshold = rx.param(100.0)
    path = write_geotiff(tmp_path / "gradient.tif", gradient(3, 128, np.uint8))
    source = open_source(path)
    red, green, blue = source
    color = rx.rgb(rx.where(red * gain > threshold, red, 0), green, blue)
    layer = RasterLayer(source, render_tile=color)

    widget = layer.parameter(threshold)
    assert layer._program is not None
    parameters = json.loads(layer._shader)["parameters"]
    assert (widget._slot, widget.value) == (layer._program.slot_of(threshold), 100.0)
    assert parameters[widget._slot]["default"] == 100.0


def test_a_float32_parameter_takes_an_int_as_a_float(tmp_path):
    threshold = rx.param(100.0)
    widget = threshold_layer(tmp_path, threshold).parameter(threshold)

    widget.value = 120
    assert widget.value == 120.0
    assert isinstance(widget.value, float)


@pytest.mark.parametrize("value", [True, "120", None])
def test_a_float32_parameter_refuses_a_value_that_is_not_a_number(tmp_path, value):
    threshold = rx.param(100.0)
    widget = threshold_layer(tmp_path, threshold).parameter(threshold)

    with pytest.raises(TraitError, match="takes a float or an int"):
        widget.value = value


@pytest.mark.parametrize("value", [float("nan"), float("inf"), 1e39])
def test_a_float32_parameter_refuses_a_value_that_is_not_a_finite_float32(
    tmp_path,
    value,
):
    threshold = rx.param(100.0)
    widget = threshold_layer(tmp_path, threshold).parameter(threshold)

    with pytest.raises(TraitError, match="finite float32"):
        widget.value = value
    assert widget.value == 100.0


def test_a_parameter_of_another_data_type_has_no_widget_yet(tmp_path):
    threshold = rx.param(100)
    path = write_geotiff(tmp_path / "gradient.tif", gradient(3, 128, np.uint8))
    source = open_source(path)
    red, green, blue = source
    color = rx.rgb(rx.where(red.astype("int32") > threshold, red, 0), green, blue)
    layer = RasterLayer(source, render_tile=color)

    with pytest.raises(TraitError, match="int32 parameter has no widget yet"):
        layer.parameter(threshold)


def test_a_layer_of_a_callback_has_no_parameter(tmp_path):
    from async_geotiff import GeoTIFF
    from obstore.store import LocalStore

    path = write_geotiff(tmp_path / "gradient.tif", gradient(3, 128, np.uint8))
    geotiff = asyncio.run(GeoTIFF.open(path.name, store=LocalStore(path.parent)))

    def render_tile(tile: Tile) -> EncodedImage | None:  # noqa: ARG001
        return None

    layer = RasterLayer.from_geotiff(geotiff, render_tile=render_tile)

    with pytest.raises(ValueError, match="render_tile callback"):
        layer.parameter(rx.param(100.0))


def test_a_new_value_compiles_nothing(tmp_path):
    threshold = rx.param(100.0)
    layer = threshold_layer(tmp_path, threshold)
    widget = layer.parameter(threshold)
    shaders = []
    layer.observe(shaders.append, "_shader")

    widget.value = 150.0
    assert shaders == []

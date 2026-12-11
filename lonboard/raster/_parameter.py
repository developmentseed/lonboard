"""The widget of a parameter of the expression of a raster layer."""

from __future__ import annotations

import math
from typing import Any, Literal

import numpy as np
from traitlets import TraitError, TraitType, validate

import lonboard.traits as t
from lonboard._base import BaseWidget

DataType = Literal["bool", "int32", "uint32", "float32"]
"""The data type of a parameter of raster-expr."""


class ParameterWidget(BaseWidget):
    """The value of one parameter of the expression of a [RasterLayer][lonboard.RasterLayer].

    [`RasterLayer.parameter`][lonboard.RasterLayer.parameter] gives the widget of a
    parameter. Link a slider to `value` with
    [jsdlink][ipywidgets.widgets.widget_link.jsdlink], and the browser draws the
    tiles again at each step of the slider. A step needs no new tile and no work in
    Python, so the map moves while Python runs another cell.

    !!! warning
        Expressions are experimental. This API can change in a later version.
    """

    _slot = t.Int()
    """The slot of the parameter in the program of the layer."""

    # A trait of any value, as `Any` is, but not `None`: `Any` takes `None` with no
    # validation. `_check_value` checks each value against the data type.
    value: TraitType[float, float] = TraitType().tag(sync=True)
    """The value of the parameter, which the layer draws with.

    A `float32` parameter takes a `float` or an `int`.
    """

    _data_type: DataType
    """The data type of the parameter, which says which values it takes."""

    def __init__(self, *, slot: int, data_type: DataType, value: float) -> None:
        """Make the widget of the parameter in `slot`, with its first value."""
        self._data_type = data_type
        super().__init__(_slot=slot, value=value)

    @validate("value")
    def _check_value(self, proposal: dict[str, Any]) -> float:
        """Refuse a value that the parameter cannot take, as `rx.param` does."""
        return _parse_value(self._data_type, proposal["value"])


def _parse_value(data_type: DataType, value: object) -> float:
    """Return `value` as a value of a parameter of `data_type`.

    A widget of ipywidgets refuses a value with a `TraitError`, and traitlets then
    keeps the value before it, also for a value that comes from the browser.

    Raises:
        TraitError: If `value` is not a value of `data_type`, such as a `bool` for a
            `float32` parameter, or a number that is not a finite `float32`. Also if
            `data_type` has no widget yet.

    """
    match data_type:
        # A float is a float32 in the browser, so it must be finite there too.
        case "float32":
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise TraitError(
                    f"A float32 parameter takes a float or an int, not {type(value).__name__!r}",
                )
            if not math.isfinite(value) or abs(value) > float(np.finfo(np.float32).max):
                raise TraitError(
                    f"A float32 parameter takes a finite float32, not {value!r}",
                )
            return float(value)

        # The other data types have no widget yet.
        case _:
            raise TraitError(
                f"A {data_type} parameter has no widget yet. Only a float32 parameter has one.",
            )

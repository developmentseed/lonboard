"""A RasterLayer of an XarraySource draws a DataArray, through a color or a callback."""

from __future__ import annotations

import io
import math
from typing import TYPE_CHECKING, Any

import numpy as np
import pytest
import raster_expr as rx
from PIL import Image
from test_raster_expression import color_matches, pixel_at, show

from lonboard import RasterLayer
from lonboard.raster import EncodedImage, XarraySource

if TYPE_CHECKING:
    import xarray as xr
    from playwright.sync_api import Locator, Page
else:
    xr = pytest.importorskip("xarray")

pytest.importorskip("dask")

# At zoom 1, the map of 500 pixels shows the globe from about 65 degrees south to
# 65 degrees north.
VIEW_STATE = {"longitude": 0.0, "latitude": 0.0, "zoom": 1.0}

ZONE_COLORS = {
    55.0: (200, 0, 80),
    20.0: (0, 120, 200),
    -20.0: (0, 160, 60),
    -55.0: (220, 180, 0),
}
"""The color of each zone of 45 degrees of latitude, by a latitude in the zone."""


def zones(*, north_up: bool) -> xr.DataArray:
    """Return three bands of `uint8` over the globe, with a color for each zone.

    The pixels are of 0.5 degrees, so the array has 360 rows. Its chunks of 128
    rows give tiles of 256 rows: the array has two rows of tiles, and the first
    has three zones.
    """
    latitudes = np.linspace(89.75, -89.75, 360)
    if not north_up:
        latitudes = latitudes[::-1]

    # The zone of each row, from 0 in the north to 3 in the south.
    zone = np.clip((90 - latitudes) // 45, 0, 3).astype(int)
    colors = np.array(list(ZONE_COLORS.values()), dtype=np.uint8)[zone]
    data = np.broadcast_to(colors.T[:, :, np.newaxis], (3, 360, 720))
    da = xr.DataArray(
        np.ascontiguousarray(data),
        coords={"lat": latitudes, "lon": np.linspace(-179.75, 179.75, 720)},
        dims=("band", "lat", "lon"),
    )
    return da.chunk({"lat": 128})


def render_rgb(tile: xr.DataArray) -> EncodedImage:
    """Return the three bands of a tile as a PNG."""
    rgb = np.ascontiguousarray(np.moveaxis(tile.values, 0, -1))
    buffer = io.BytesIO()
    Image.fromarray(rgb).save(buffer, format="PNG")
    return EncodedImage(data=buffer.getvalue(), media_type="image/png")


def render_of_kind(source: XarraySource, kind: str) -> Any:
    """Return a value of `render` of `kind` that draws the bands of `source`."""
    match kind:
        # A color of raster-expr, which the GPU draws.
        case "color":
            red, green, blue = source
            return rx.rgb(red, green, blue)
        # A callback, which renders an image of each tile in Python.
        case "callback":
            return render_rgb
        # A kind that this test file does not have.
        case _:
            raise ValueError(kind)


def offset_of_latitude(latitude: float, zoom: float) -> float:
    """Return the offset in pixels below the center of the map, at latitude 0."""
    mercator = math.log(math.tan(math.pi / 4 + math.radians(latitude) / 2))
    return -mercator / (2 * math.pi) * 512 * 2**zoom


def wait_for_color(
    page_session: Page,
    canvas: Locator,
    latitude: float,
    color: tuple[int, int, int],
) -> tuple[int, int, int]:
    """Wait until the map at `latitude` on its center line has `color`, and return the color that it has."""
    dy = offset_of_latitude(latitude, VIEW_STATE["zoom"])
    pixel = pixel_at(page_session, canvas, 0, dy)
    for _ in range(60):
        if color_matches(pixel, color):
            break
        page_session.wait_for_timeout(250)
        pixel = pixel_at(page_session, canvas, 0, dy)
    return pixel


@pytest.mark.usefixtures("solara_test")
@pytest.mark.parametrize(
    ("kind", "north_up"),
    [
        # The GPU reads the rows of an array, so each order of the rows is a case.
        ("color", True),
        ("color", False),
        # The page places an image by its level alone, and `test_raster.py` checks
        # that for each order. So one case checks the window that a callback gets.
        ("callback", False),
    ],
    ids=["color-north-up", "color-south-up", "callback-south-up"],
)
def test_a_data_array_draws_each_row_at_its_latitude(page_session, kind, north_up):
    """Each row is at its latitude in a tile, and each row of tiles is too."""
    source = XarraySource(zones(north_up=north_up))
    layer = RasterLayer(source, render=render_of_kind(source, kind))
    _, canvas = show(page_session, layer, VIEW_STATE)

    wrong = {}
    for latitude, color in ZONE_COLORS.items():
        drawn = wait_for_color(page_session, canvas, latitude, color)
        if not color_matches(drawn, color):
            wrong[latitude] = (drawn, color)

    assert wrong == {}

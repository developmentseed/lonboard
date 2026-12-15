"""A RasterLayer of an XarraySource draws a DataArray or a tree, through a color or a callback."""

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
from tests.test_raster_xarray_datatree import multiscale_tree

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

LEVEL_COLORS = {0.25: (200, 0, 80), 0.125: (0, 120, 200)}
"""The color of each level of `two_level_tree`, by the size of its pixels in degrees."""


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


def two_level_tree() -> xr.DataTree:
    """Return a multiscale tree of three bands over the globe, with a color for each level.

    At zoom 1, a pixel of the coarse level, of 0.25 degrees, is a third of a pixel of
    the map at the equator, so the map draws that level. At zoom 4, it is almost
    three pixels of the map, so the map draws the fine level, of 0.125 degrees.
    Chunks of 128 rows give tiles of 256 rows, as in `zones`.
    """
    levels = {}
    for name, (pixel_size, color) in enumerate(LEVEL_COLORS.items()):
        rows, columns = round(180 / pixel_size), round(360 / pixel_size)
        bands = np.broadcast_to(
            np.array(color, dtype=np.uint8)[:, np.newaxis, np.newaxis],
            (3, rows, columns),
        )
        levels[str(name)] = xr.Dataset(
            {"v": (("band", "lat", "lon"), np.ascontiguousarray(bands))},
            coords={
                "lat": np.linspace(90 - pixel_size / 2, -90 + pixel_size / 2, rows),
                "lon": np.linspace(
                    -180 + pixel_size / 2,
                    180 - pixel_size / 2,
                    columns,
                ),
            },
        ).chunk({"lat": 128})

    return multiscale_tree(levels)


@pytest.mark.usefixtures("solara_test")
def test_a_tree_draws_the_level_of_the_zoom_of_the_map(page_session):
    """On the equator, the map draws the coarse level zoomed out, and the fine level zoomed in.

    The page chooses the level of each tile that it asks for, so only a page shows
    which level the map draws at a zoom. The two zooms need one page, so they are one
    test.
    """
    source = XarraySource.from_datatree(two_level_tree())
    red, green, blue = source["v"]
    layer = RasterLayer(source, render=rx.rgb(red, green, blue))
    m, canvas = show(page_session, layer, VIEW_STATE)
    coarse, fine = LEVEL_COLORS.values()

    zoomed_out = wait_for_color(page_session, canvas, 0.0, coarse)
    m.set_view_state(zoom=4)
    zoomed_in = wait_for_color(page_session, canvas, 0.0, fine)

    assert color_matches(zoomed_out, coarse), f"zoom 1 drew {zoomed_out}"
    assert color_matches(zoomed_in, fine), f"zoom 4 drew {zoomed_in}"

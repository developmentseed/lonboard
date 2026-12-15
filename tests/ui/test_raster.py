"""RasterLayer tiles rendered in Python show up on the map."""

import io

import morecantile
import pytest
from affine import Affine
from PIL import Image
from pyproj import CRS
from test_utils import setup_map_widget

from lonboard import Map, RasterLayer
from lonboard._geoarrow.ops import Bbox
from lonboard.raster import (
    AffineLevel,
    AffineTileset,
    EncodedImage,
)

pmtiles_tile = pytest.importorskip("pmtiles.tile")

TILE_COLOR = (200, 0, 80)


def solid_png(color: tuple[int, int, int], size: tuple[int, int] = (256, 256)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


class SolidColorPMTilesReader:
    """A stand-in for `async_pmtiles.PMTilesReader` whose tiles are all one color."""

    tile_type = pmtiles_tile.TileType.PNG
    minzoom = 0
    maxzoom = 6
    bounds = (-180.0, -85.0, 180.0, 85.0)
    center = (0.0, 0.0, 2)

    def __init__(self) -> None:
        self._tile = solid_png(TILE_COLOR)

    async def get_tile(self, x: int, y: int, z: int) -> bytes:  # noqa: ARG002
        return self._tile


def center_pixel(page_session, canvas) -> tuple[int, int, int]:
    canvas_box = canvas.bounding_box()
    assert canvas_box is not None
    png = page_session.screenshot(
        clip={
            "x": canvas_box["x"] + canvas_box["width"] / 2,
            "y": canvas_box["y"] + canvas_box["height"] / 2,
            "width": 1,
            "height": 1,
        },
    )
    pixel = Image.open(io.BytesIO(png)).convert("RGB").getpixel((0, 0))
    assert isinstance(pixel, tuple)
    r, g, b = pixel
    return (r, g, b)


def color_matches(pixel: tuple[int, int, int], expected: tuple[int, int, int]) -> bool:
    return all(abs(a - b) <= 2 for a, b in zip(pixel, expected, strict=True))


@pytest.mark.usefixtures("solara_test")
def test_pmtiles_tiles_render(page_session):
    layer = RasterLayer.from_pmtiles(SolidColorPMTilesReader())  # type: ignore[arg-type]
    m = Map(layer, view_state={"longitude": 0, "latitude": 0, "zoom": 3})
    # No basemap, so the only thing on the map is the raster tiles
    m.basemap = None
    canvas = setup_map_widget(page_session, m)

    pixel = center_pixel(page_session, canvas)
    for _ in range(60):
        if color_matches(pixel, TILE_COLOR):
            break
        page_session.wait_for_timeout(250)
        pixel = center_pixel(page_session, canvas)

    assert color_matches(pixel, TILE_COLOR), (
        f"Tiles never rendered: center pixel is {pixel}, expected {TILE_COLOR}"
    )


def wait_for_tile_requests_to_stop(page_session, requests: list) -> int:
    """Wait until no tile has been requested for 1.5 s, and return the count."""
    count, quiet_ms = len(requests), 0
    for _ in range(120):
        page_session.wait_for_timeout(250)
        if len(requests) != count:
            count, quiet_ms = len(requests), 0
        elif (quiet_ms := quiet_ms + 250) >= 1500:
            break
    return count


@pytest.mark.usefixtures("solara_test")
def test_web_mercator_tiles_not_refetched_on_rerender(page_session):
    """A WebMercatorQuad grid, converted from a TileMatrixSet, keeps its tiles on re-render."""
    png = solid_png(TILE_COLOR)
    requests = []

    async def fetch_tile(x: int, y: int, z: int) -> bytes:
        requests.append((x, y, z))
        return png

    layer = RasterLayer._from_tiles(
        _tileset=AffineTileset.from_tms(morecantile.tms.get("WebMercatorQuad")),
        _fetch_tile=fetch_tile,
        _render_tile=lambda data: EncodedImage(data=data, media_type="image/png"),
        _bounds=Bbox(-180, -85, 180, 85),
    )
    m = Map(layer, view_state={"longitude": 0, "latitude": 0, "zoom": 3})
    m.basemap = None
    setup_map_widget(page_session, m)
    loaded = wait_for_tile_requests_to_stop(page_session, requests)
    assert loaded > 0

    # Re-renders the map, which must reuse the tiles it already has
    layer.opacity = 0.5

    assert wait_for_tile_requests_to_stop(page_session, requests) == loaded


def wait_for_tiles(
    page_session,
    canvas,
    expected: tuple[int, int, int],
) -> tuple[int, int, int]:
    pixel = center_pixel(page_session, canvas)
    for _ in range(60):
        if color_matches(pixel, expected):
            break
        page_session.wait_for_timeout(250)
        pixel = center_pixel(page_session, canvas)
    return pixel


@pytest.mark.usefixtures("solara_test")
def test_affine_levels_tiles_render(page_session):
    """A grid given as affine levels is drawn through deck.gl-raster's AffineTileset."""
    # One 360 by 180 pixel level over the whole globe, so the single tile covers
    # the map center at (0, 0).
    level = AffineLevel(
        Affine(1.0, 0.0, -180.0, 0.0, -1.0, 90.0),
        width=360,
        height=180,
        tile_width=512,
        tile_height=512,
    )
    tile_png = solid_png(TILE_COLOR, size=(360, 180))

    async def fetch_tile(x: int, y: int, z: int) -> bytes:  # noqa: ARG001
        return tile_png

    def render_tile(tile: bytes) -> EncodedImage:
        return EncodedImage(data=tile, media_type="image/png")

    layer = RasterLayer._from_tiles(
        _tileset=AffineTileset([level], crs=CRS.from_epsg(4326)),
        _fetch_tile=fetch_tile,
        _render_tile=render_tile,
        _bounds=Bbox(-180.0, -90.0, 180.0, 90.0),
        _center=(0.0, 0.0),
    )
    m = Map(layer, view_state={"longitude": 0, "latitude": 0, "zoom": 3})
    m.basemap = None
    canvas = setup_map_widget(page_session, m)

    pixel = wait_for_tiles(page_session, canvas, TILE_COLOR)
    assert color_matches(pixel, TILE_COLOR), (
        f"Tiles never rendered: center pixel is {pixel}, expected {TILE_COLOR}"
    )


NORTH_COLOR = (200, 0, 80)
SOUTH_COLOR = (0, 120, 200)


def two_color_png(
    upper: tuple[int, int, int],
    lower: tuple[int, int, int],
    size: tuple[int, int],
) -> bytes:
    """Return a PNG whose upper half is `upper` and whose lower half is `lower`."""
    width, height = size
    image = Image.new("RGB", size, lower)
    image.paste(upper, (0, 0, width, height // 2))
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    return buf.getvalue()


def pixel_below_center(page_session, canvas, offset: float) -> tuple[int, int, int]:
    """Return the pixel `offset` CSS pixels below the center of the map."""
    canvas_box = canvas.bounding_box()
    assert canvas_box is not None
    png = page_session.screenshot(
        clip={
            "x": canvas_box["x"] + canvas_box["width"] / 2,
            "y": canvas_box["y"] + canvas_box["height"] / 2 + offset,
            "width": 1,
            "height": 1,
        },
    )
    pixel = Image.open(io.BytesIO(png)).convert("RGB").getpixel((0, 0))
    assert isinstance(pixel, tuple)
    r, g, b = pixel
    return (r, g, b)


@pytest.mark.usefixtures("solara_test")
@pytest.mark.parametrize(
    ("transform", "upper", "lower"),
    [
        # Row 0 of the array is at the north.
        (Affine(1.0, 0.0, -180.0, 0.0, -1.0, 90.0), NORTH_COLOR, SOUTH_COLOR),
        # Row 0 of the array is at the south.
        (Affine(1.0, 0.0, -180.0, 0.0, 1.0, -90.0), SOUTH_COLOR, NORTH_COLOR),
    ],
    ids=["north-up", "south-up"],
)
def test_affine_level_draws_each_row_at_its_latitude(
    page_session,
    transform,
    upper,
    lower,
):
    """Row 0 of a tile is at the origin of its level, also where `e > 0`."""
    level = AffineLevel(
        transform,
        width=360,
        height=180,
        tile_width=512,
        tile_height=512,
    )
    tile_png = two_color_png(upper, lower, size=(360, 180))

    async def fetch_tile(x: int, y: int, z: int) -> bytes:  # noqa: ARG001
        return tile_png

    def render_tile(tile: bytes) -> EncodedImage:
        return EncodedImage(data=tile, media_type="image/png")

    layer = RasterLayer._from_tiles(
        _tileset=AffineTileset([level], crs=CRS.from_epsg(4326)),
        _fetch_tile=fetch_tile,
        _render_tile=render_tile,
        _bounds=Bbox(-180.0, -90.0, 180.0, 90.0),
        _center=(0.0, 0.0),
    )
    m = Map(layer, view_state={"longitude": 0, "latitude": 0, "zoom": 3})
    m.basemap = None
    canvas = setup_map_widget(page_session, m)

    # At zoom 3, 60 pixels from the center are about 10 degrees of latitude.
    north = pixel_below_center(page_session, canvas, -60)
    for _ in range(60):
        if color_matches(north, NORTH_COLOR):
            break
        page_session.wait_for_timeout(250)
        north = pixel_below_center(page_session, canvas, -60)

    south = pixel_below_center(page_session, canvas, 60)
    assert color_matches(north, NORTH_COLOR), (
        f"The pixel north of the equator is {north}, expected {NORTH_COLOR}"
    )
    assert color_matches(south, SOUTH_COLOR), (
        f"The pixel south of the equator is {south}, expected {SOUTH_COLOR}"
    )


@pytest.mark.usefixtures("solara_test")
@pytest.mark.parametrize(
    ("transform", "first_row", "second_row"),
    [
        # Row 0 of the tiles is at the north.
        (Affine(1.0, 0.0, -180.0, 0.0, -1.0, 90.0), NORTH_COLOR, SOUTH_COLOR),
        # Row 0 of the tiles is at the south.
        (Affine(1.0, 0.0, -180.0, 0.0, 1.0, -90.0), SOUTH_COLOR, NORTH_COLOR),
    ],
    ids=["north-up", "south-up"],
)
def test_affine_level_draws_each_tile_row_at_its_latitude(
    page_session,
    transform,
    first_row,
    second_row,
):
    """Tile row 0 is at the origin of its level, also where `e > 0`."""
    # Two rows of four tiles of 90 by 90 pixels, so the equator is the edge
    # between the two rows of tiles.
    level = AffineLevel(
        transform,
        width=360,
        height=180,
        tile_width=90,
        tile_height=90,
    )
    row_pngs = [
        solid_png(first_row, size=(90, 90)),
        solid_png(second_row, size=(90, 90)),
    ]

    async def fetch_tile(x: int, y: int, z: int) -> bytes:  # noqa: ARG001
        return row_pngs[y]

    def render_tile(tile: bytes) -> EncodedImage:
        return EncodedImage(data=tile, media_type="image/png")

    layer = RasterLayer._from_tiles(
        _tileset=AffineTileset([level], crs=CRS.from_epsg(4326)),
        _fetch_tile=fetch_tile,
        _render_tile=render_tile,
        _bounds=Bbox(-180.0, -90.0, 180.0, 90.0),
        _center=(0.0, 0.0),
    )
    m = Map(layer, view_state={"longitude": 0, "latitude": 0, "zoom": 3})
    m.basemap = None
    canvas = setup_map_widget(page_session, m)

    # At zoom 3, 60 pixels from the center are about 10 degrees of latitude.
    north = pixel_below_center(page_session, canvas, -60)
    for _ in range(60):
        if color_matches(north, NORTH_COLOR):
            break
        page_session.wait_for_timeout(250)
        north = pixel_below_center(page_session, canvas, -60)

    south = pixel_below_center(page_session, canvas, 60)
    assert color_matches(north, NORTH_COLOR), (
        f"The pixel north of the equator is {north}, expected {NORTH_COLOR}"
    )
    assert color_matches(south, SOUTH_COLOR), (
        f"The pixel south of the equator is {south}, expected {SOUTH_COLOR}"
    )


@pytest.mark.usefixtures("solara_test")
def test_from_xarray_tiles_render(page_session):
    """A DataArray over lon/lat is drawn through from_xarray."""
    np = pytest.importorskip("numpy")
    xr = pytest.importorskip("xarray")

    da = xr.DataArray(
        np.zeros((180, 360), dtype="f4"),
        coords={
            "lat": np.linspace(89.5, -89.5, 180),
            "lon": np.linspace(-179.5, 179.5, 360),
        },
        dims=("lat", "lon"),
    )

    def render(tile: xr.DataArray) -> EncodedImage:
        png = solid_png(TILE_COLOR, size=(tile.sizes["lon"], tile.sizes["lat"]))
        return EncodedImage(data=png, media_type="image/png")

    layer = RasterLayer.from_xarray(da, render=render)
    m = Map(layer, view_state={"longitude": 0, "latitude": 0, "zoom": 3})
    m.basemap = None
    canvas = setup_map_widget(page_session, m)

    pixel = wait_for_tiles(page_session, canvas, TILE_COLOR)
    assert color_matches(pixel, TILE_COLOR), (
        f"Tiles never rendered: center pixel is {pixel}, expected {TILE_COLOR}"
    )

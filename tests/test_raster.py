from __future__ import annotations

import pytest
from affine import Affine
from pyproj import CRS
from traitlets import TraitError

from lonboard import RasterLayer
from lonboard.raster import AffineLevel, AffineTileset
from lonboard.traits._raster import meters_per_unit, serialize_tileset


def test_affine_level_rejects_nonpositive_size():
    with pytest.raises(ValueError, match="width"):
        AffineLevel(Affine.identity(), width=0, height=1, tile_width=1, tile_height=1)


def test_meters_per_unit():
    assert meters_per_unit(CRS.from_epsg(32612)) == 1.0
    assert meters_per_unit(CRS.from_epsg(4326)) == pytest.approx(111319.4907932736)
    # NAD83 / California zone 3 is in US survey feet
    assert meters_per_unit(CRS.from_epsg(2227)) == 0.30480060960121924


def test_meters_per_unit_does_not_read_the_name_of_the_unit():
    utm = CRS.from_epsg(32612).to_wkt()
    assert utm.count('LENGTHUNIT["metre",1]') > 0
    # A WKT can name the same unit in another way.
    renamed = CRS.from_wkt(
        utm.replace('LENGTHUNIT["metre",1]', 'LENGTHUNIT["meters",1]'),
    )
    assert renamed.axis_info[0].unit_name == "meters"
    assert meters_per_unit(renamed) == 1.0


def test_meters_per_unit_of_a_unit_with_no_branch_of_its_own():
    kilometres = CRS.from_proj4("+proj=utm +zone=12 +datum=WGS84 +units=km")
    assert meters_per_unit(kilometres) == 1000.0


def test_serialize_tileset_matches_deck_gl_raster_options():
    level = AffineLevel(
        Affine(10.0, 0.0, 300000.0, 0.0, 10.0, 3990240.0),  # south-up: e > 0
        width=10980,
        height=10980,
        tile_width=512,
        tile_height=256,
    )
    tileset = AffineTileset([level], crs=CRS.from_epsg(32612))
    assert serialize_tileset(tileset, None) == [
        {
            "affine": [10.0, 0.0, 300000.0, 0.0, 10.0, 3990240.0],
            "arrayWidth": 10980,
            "arrayHeight": 10980,
            "tileWidth": 512,
            "tileHeight": 256,
            "mpu": 1.0,
        },
    ]


def test_serialize_tileset_none():
    assert serialize_tileset(None, None) is None


def test_affine_tileset_sorts_levels_coarsest_first():
    coarse = AffineLevel(Affine(2.0, 0.0, 0.0, 0.0, -2.0, 100.0), 10, 10, 512, 512)
    fine = AffineLevel(Affine(1.0, 0.0, 0.0, 0.0, -1.0, 100.0), 20, 20, 512, 512)
    tileset = AffineTileset([fine, coarse], crs=CRS.from_epsg(3857))
    assert tileset.levels == (coarse, fine)


def test_affine_tileset_rejects_levels_of_one_pixel_size():
    level = AffineLevel(Affine(2.0, 0.0, 0.0, 0.0, -2.0, 100.0), 10, 10, 512, 512)
    shifted = AffineLevel(Affine(2.0, 0.0, 20.0, 0.0, -2.0, 100.0), 10, 10, 512, 512)
    with pytest.raises(ValueError, match="different pixel sizes"):
        AffineTileset([level, shifted], crs=CRS.from_epsg(3857))


def test_affine_tileset_rejects_empty():
    with pytest.raises(ValueError, match="at least one level"):
        AffineTileset([], crs=CRS.from_epsg(3857))


async def _no_tile(x: int, y: int, z: int) -> None:  # noqa: ARG001
    return None


def _no_render(tile: None) -> None:  # noqa: ARG001
    return None


def _level() -> AffineLevel:
    return AffineLevel(
        Affine(1.0, 0.0, -180.0, 0.0, -1.0, 90.0),
        width=360,
        height=180,
        tile_width=512,
        tile_height=512,
    )


def test_tileset_state():
    layer = RasterLayer._from_tiles(
        _tileset=AffineTileset([_level()], crs=CRS.from_epsg(4326)),
        _fetch_tile=_no_tile,
        _render_tile=_no_render,
    )
    state = layer.get_state()
    assert state["_tileset"][0]["arrayWidth"] == 360
    assert state["_tileset"][0]["mpu"] == pytest.approx(111319.4907932736)
    # The CRS comes from the tileset
    assert layer._crs.to_epsg() == 4326


def test_layer_requires_tileset_or_crs():
    with pytest.raises(ValueError, match="_crs"):
        RasterLayer._from_tiles(
            _tileset=None,
            _fetch_tile=_no_tile,
            _render_tile=_no_render,
        )


@pytest.mark.parametrize("bad", [[_level()], {"levels": [_level()]}])
def test_tileset_trait_rejects_non_tilesets(bad):
    with pytest.raises(TraitError):
        RasterLayer._from_tiles(
            _tileset=bad,
            _crs="EPSG:4326",
            _fetch_tile=_no_tile,
            _render_tile=_no_render,
        )


def test_from_pmtiles_uses_web_mercator_tiles():
    pmtiles_tile = pytest.importorskip("pmtiles.tile")

    class FakePMTilesReader:
        """Implements the parts of `async_pmtiles.PMTilesReader` that RasterLayer uses."""

        tile_type = pmtiles_tile.TileType.PNG
        minzoom = 2
        maxzoom = 8
        bounds = (-10.0, -20.0, 30.0, 40.0)
        center = (10.0, 10.0, 4)

        async def get_tile(self, x: int, y: int, z: int) -> bytes | None:  # noqa: ARG002
            return None

    layer = RasterLayer.from_pmtiles(FakePMTilesReader())  # type: ignore[arg-type]

    state = layer.get_state()
    # No grid tells the frontend to request standard XYZ tiles
    assert state["_tileset"] is None
    assert layer._crs.to_epsg() == 3857
    assert layer.min_zoom == 2
    assert layer.max_zoom == 8
    assert layer.extent == [-10.0, -20.0, 30.0, 40.0]


def test_from_tms():
    morecantile = pytest.importorskip("morecantile")
    tms = morecantile.tms.get("WebMercatorQuad")
    tileset = AffineTileset.from_tms(tms)
    assert tileset.crs.to_epsg() == 3857
    assert len(tileset.levels) == len(tms.tileMatrices)


def test_from_tms_bottom_left_origin():
    morecantile = pytest.importorskip("morecantile")
    tms = morecantile.tms.get("WebMercatorQuad")
    matrix = tms.tileMatrices[0].model_copy(update={"cornerOfOrigin": "bottomLeft"})
    level = AffineTileset.from_tms(
        tms.model_copy(update={"tileMatrices": [matrix]}),
    ).levels[0]
    assert level.transform.e > 0


@pytest.mark.parametrize(
    "name",
    [
        "CanadianNAD83_LCC",
        "EuropeanETRS89_LAEAQuad",
        "LINZAntarticaMapTilegrid",
        "NZTM2000Quad",
        "UPSAntarcticWGS84Quad",
        "UPSArcticWGS84Quad",
        "UTM31WGS84Quad",
        "WGS1984Quad",
        "WebMercatorQuad",
        "WorldCRS84Quad",
        "WorldMercatorWGS84Quad",
    ],
)
def test_from_tms_origin_follows_the_axis_order_of_the_crs(name):
    morecantile = pytest.importorskip("morecantile")
    tms = morecantile.tms.get(name)
    tileset = AffineTileset.from_tms(tms)
    for matrix, level in zip(tms.tileMatrices, tileset.levels, strict=True):
        corner = tms.xy_bounds(morecantile.Tile(0, 0, int(matrix.id)))
        assert (level.transform.c, level.transform.f) == pytest.approx(
            (corner.left, corner.top),
        )


def test_from_tms_rejects_variable_matrix_widths():
    morecantile = pytest.importorskip("morecantile")
    with pytest.raises(ValueError, match="variableMatrixWidths"):
        AffineTileset.from_tms(morecantile.tms.get("GNOSISGlobalGrid"))


class FakeOverview:
    def __init__(self, scale: int) -> None:
        self.transform = Affine(
            10.0 * scale,
            0.0,
            300000.0,
            0.0,
            -10.0 * scale,
            4100040.0,
        )
        self.width = 1024 // scale
        self.height = 1024 // scale
        self.tile_width = 256
        self.tile_height = 256


class FakeGeoTIFF(FakeOverview):
    """Implements the parts of `async_geotiff.GeoTIFF` that from_geotiff uses."""

    crs = CRS.from_epsg(32612)
    bounds = (300000.0, 4089800.0, 310240.0, 4100040.0)

    def __init__(self) -> None:
        super().__init__(1)
        # async-geotiff lists overviews finest first
        self.overviews = [FakeOverview(2), FakeOverview(4)]


def test_from_geotiff_levels_are_coarsest_first():
    layer = RasterLayer.from_geotiff(FakeGeoTIFF(), render=_no_render)  # type: ignore[arg-type]
    levels = layer._tileset.levels
    assert [lvl.transform.a for lvl in levels] == [40.0, 20.0, 10.0]
    assert [lvl.width for lvl in levels] == [256, 512, 1024]
    assert layer._crs.to_epsg() == 32612

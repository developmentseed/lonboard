import warnings

import geopandas as gpd
import numpy as np
import pytest
import shapely
from geodatasets import get_path
from traitlets import TraitError

from lonboard import BitmapTileLayer, Map, ScatterplotLayer, SolidPolygonLayer, viz
from lonboard.basemap import MaplibreBasemap
from lonboard.experimental.view import FirstPersonView, GlobeView, OrthographicView
from lonboard.view_state import (
    FirstPersonViewState,
    GlobeViewState,
    MapViewState,
    OrthographicViewState,
)


def test_map_fails_with_unexpected_argument():
    gpd = pytest.importorskip("geopandas")
    shapely = pytest.importorskip("shapely")

    points = shapely.points([1, 2], [3, 4])
    gdf = gpd.GeoDataFrame(geometry=points)

    layer = ScatterplotLayer.from_geopandas(gdf)

    with pytest.raises(TypeError, match="Unexpected keyword argument"):
        _map = Map(layer, unknown_keyword="foo")


def allow_layers_positional_argument():
    gpd = pytest.importorskip("geopandas")

    gdf = gpd.read_file(gpd.datasets.get_path("nybb"))

    layer = SolidPolygonLayer.from_geopandas(gdf)
    _m = Map([layer])


def allow_single_layer():
    gpd = pytest.importorskip("geopandas")

    gdf = gpd.read_file(gpd.datasets.get_path("nybb"))

    layer = SolidPolygonLayer.from_geopandas(gdf)
    _m = Map(layer)


def test_map_basemap_non_url():
    with pytest.raises(TraitError, match=r"expected to be a HTTP\(s\) URL"):
        _m = Map([], basemap=MaplibreBasemap(style="hello world"))


def test_map_default_basemap():
    m = Map([])
    assert isinstance(m.basemap, MaplibreBasemap), (
        "Default basemap should be MaplibreBasemap"
    )

    assert m.basemap.mode == MaplibreBasemap().mode, "Should match default parameters"
    assert m.basemap.style == MaplibreBasemap().style, "Should match default parameters"


def test_view_state_empty_input():
    m = Map([], view_state={})
    assert m.view_state == MapViewState()


def test_view_state_partial_dict():
    view_state = {
        "longitude": -122.45,
        "latitude": 37.8,
    }
    m = Map([], view_state=view_state)
    assert m.view_state == MapViewState(**view_state)


def test_view_state_globe_view_dict():
    view_state = {
        "longitude": -122.45,
        "latitude": 37.8,
        "zoom": 2.0,
    }
    m = Map(
        [],
        view=GlobeView(),
        view_state=view_state,
        basemap=MaplibreBasemap(mode="interleaved"),
    )
    assert m.view_state == GlobeViewState(**view_state)


def test_view_state_globe_view_dict_before_view():
    view_state = {
        "longitude": -122.45,
        "latitude": 37.8,
        "zoom": 2.0,
    }
    m = Map(
        [],
        view_state=view_state,
        view=GlobeView(),
        basemap=MaplibreBasemap(mode="interleaved"),
    )
    assert m.view_state == GlobeViewState(**view_state)


def test_view_state_globe_view_instance():
    view_state = GlobeViewState(longitude=-122.45, latitude=37.8, zoom=2.0)
    m = Map(
        [],
        view=GlobeView(),
        view_state=view_state,
        basemap=MaplibreBasemap(mode="interleaved"),
    )
    assert m.view_state == view_state


def test_view_state_first_person_dict():
    view_state = {
        "longitude": -122.45,
        "latitude": 37.8,
        "position": [0, 0, 10],
    }
    m = Map([], view=FirstPersonView(), view_state=view_state)
    assert m.view_state == FirstPersonViewState(**view_state)


def test_view_state_filters_transition_keys():
    """camelCase transition* keys from the frontend should be silently ignored."""
    view_state = {
        "longitude": -122.45,
        "latitude": 37.8,
        "zoom": 4.0,
        "transitionDuration": 1000,
        "transitionInterpolator": {"type": "FlyToInterpolator"},
    }
    m = Map([], view_state=view_state)
    assert m.view_state == MapViewState(longitude=-122.45, latitude=37.8, zoom=4.0)


def test_view_state_orthographic_view_empty():
    view_state = {}
    m = Map([], view=OrthographicView(), view_state=view_state)
    assert m.view_state == OrthographicViewState(**view_state)


def test_set_view_state_map_view_kwargs():
    m = Map([])
    set_state = {
        "longitude": -100,
        "latitude": 40,
        "zoom": 5,
        "pitch": 30,
        "bearing": 45,
    }
    m.set_view_state(**set_state)
    assert m.view_state == MapViewState(**set_state)


def test_set_view_state_map_view_instance():
    m = Map([])
    set_state = MapViewState(longitude=-100, latitude=40, zoom=5, pitch=30, bearing=45)
    m.set_view_state(set_state)
    assert m.view_state == set_state


def test_set_view_state_partial_update():
    m = Map([], view_state={"longitude": -100, "latitude": 40, "zoom": 5})
    m.set_view_state(latitude=45)
    assert m.view_state == MapViewState(longitude=-100, latitude=45, zoom=5)


def test_globe_view_state_partial_update():
    m = Map(
        [],
        view=GlobeView(),
        view_state={"longitude": -100, "latitude": 40, "zoom": 5},
        basemap=MaplibreBasemap(mode="interleaved"),
    )
    m.set_view_state(latitude=45)
    assert m.view_state == GlobeViewState(longitude=-100, latitude=45, zoom=5)


def test_set_view_state_orbit():
    m = Map(
        [],
        view=FirstPersonView(),
        view_state={"longitude": -100, "latitude": 40},
    )
    new_view_state = FirstPersonViewState(
        longitude=-120,
        latitude=50,
        position=(0, 0, 10),
    )
    m.set_view_state(new_view_state)
    assert m.view_state == new_view_state


def test_map_view_validate_globe_view_basemap():
    with pytest.raises(
        TraitError,
        match=r"GlobeView requires the basemap mode to be 'interleaved'.",
    ):
        Map([], view=GlobeView(), basemap=MaplibreBasemap(mode="overlaid"))

    # Start with interleaved then try to set overlaid
    m = Map([], view=GlobeView(), basemap=MaplibreBasemap(mode="interleaved"))
    with pytest.raises(
        TraitError,
        match=r"GlobeView requires the basemap mode to be 'interleaved'.",
    ):
        m.basemap = MaplibreBasemap(mode="overlaid")

    # Start with overlaid then try to set to GlobeView
    m = Map([], basemap=MaplibreBasemap(mode="overlaid"))
    with pytest.raises(
        TraitError,
        match=r"GlobeView requires the basemap mode to be 'interleaved'.",
    ):
        m.view = GlobeView()


def test_default_view_state_inferred():
    gdf = gpd.read_file(get_path("nybb"))
    m = viz(gdf)
    view_state = m.view_state
    assert isinstance(view_state, MapViewState)
    assert view_state.longitude - (-73.90) < 1e-2
    assert view_state.latitude - 40.67 < 1e-2
    assert view_state.zoom == 9


def point_layer(num_chunks: int, **kwargs: bool) -> ScatterplotLayer:
    """Create a layer of points where each point is in its own chunk."""
    points = shapely.points(np.linspace(-10, 10, num_chunks), 0)
    gdf = gpd.GeoDataFrame(geometry=points, crs="EPSG:4326")
    return ScatterplotLayer.from_geopandas(gdf, _rows_per_chunk=1, **kwargs)


def test_warns_when_chunks_exceed_picking_limit():
    layer = point_layer(256)
    with pytest.warns(UserWarning, match="256 chunks"):
        Map(layer)


def test_no_warning_at_picking_limit():
    layer = point_layer(255)
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        Map(layer)


def test_chunks_of_all_layers_count_towards_picking_limit():
    layers = [point_layer(200), point_layer(56)]
    with pytest.warns(UserWarning, match="256 chunks"):
        Map(layers)


def test_layer_without_table_counts_as_one_chunk():
    tile_layer = BitmapTileLayer(data="https://example.com/{z}/{x}/{y}.png")
    layers = [tile_layer, point_layer(255)]
    with pytest.warns(UserWarning, match="256 chunks"):
        Map(layers)


def test_add_layer_warns_when_chunks_exceed_picking_limit():
    m = Map(point_layer(255))
    new_layer = point_layer(1)
    with pytest.warns(UserWarning, match="256 chunks"):
        m.add_layer(new_layer)


def test_assigning_layers_warns_when_chunks_exceed_picking_limit():
    m = Map([])
    layer = point_layer(256)
    with pytest.warns(UserWarning, match="256 chunks"):
        m.layers = [layer]


@pytest.mark.parametrize("trait", ["pickable", "visible"])
def test_layers_that_cannot_be_picked_do_not_count_towards_picking_limit(trait: str):
    layers = [point_layer(255), point_layer(255, **{trait: False})]
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        Map(layers)


def test_error_outputs_are_those_of_the_map_its_layers_and_its_controls():
    layer = point_layer(1)
    m = Map(layer)
    expected = (
        m._error_output,
        layer._error_output,
        *(control._error_output for control in m.controls),
    )
    assert m._error_outputs == expected


def test_error_outputs_follow_a_new_layer():
    m = Map([])
    layer = point_layer(1)
    m.add_layer(layer)
    assert layer._error_output in m._error_outputs


def test_error_outputs_have_the_output_of_a_layer_one_time():
    layer = point_layer(1)
    m = Map([layer, layer])
    assert m._error_outputs.count(layer._error_output) == 1


def test_export_has_no_text_of_an_error():
    layer = point_layer(1)
    m = Map(layer)
    layer._error_output.append_stderr("Tile 12/1206/1539 did not load.")
    assert "did not load" not in m.to_html()


def test_export_leaves_the_errors_on_the_map():
    layer = point_layer(1)
    m = Map(layer)
    layer._error_output.append_stderr("Tile 12/1206/1539 did not load.")
    m.to_html()
    assert len(layer._error_output.outputs) == 1

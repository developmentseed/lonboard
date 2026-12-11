"""Shared fixtures for UI tests."""

import sys
from pathlib import Path
from typing import Any

import geopandas as gpd
import pytest
from shapely.geometry import Point

from lonboard import Map
from lonboard.layer import ScatterplotLayer

# Add project root and tests/ui directories to path
project_root = Path(__file__).parent.parent.parent
tests_ui_dir = Path(__file__).parent
sys.path.insert(0, str(project_root))
sys.path.insert(0, str(tests_ui_dir))

# Chromium has WebGPU behind the first flag on Linux. The second one picks
# SwiftShader, its software adapter, so each machine tests the same adapter, with or
# without a GPU, as in CI.
WEBGPU_ARGS = ["--enable-unsafe-webgpu", "--use-webgpu-adapter=swiftshader"]


@pytest.fixture(scope="session")
def browser_type_launch_args(
    browser_type_launch_args: dict[str, Any],
) -> dict[str, Any]:
    """Launch Chromium with WebGPU, for the layers that draw an expression."""
    return {
        **browser_type_launch_args,
        "args": [*browser_type_launch_args.get("args", []), *WEBGPU_ARGS],
    }


@pytest.fixture
def sample_geodataframe():
    """Simple GeoDataFrame for testing."""
    return gpd.GeoDataFrame(
        {"name": ["test_point"], "value": [1]},
        geometry=[Point(0, 0)],
        crs="EPSG:4326",
    )


@pytest.fixture
def sample_layer(sample_geodataframe):
    """Scatterplot layer for testing."""
    return ScatterplotLayer.from_geopandas(
        sample_geodataframe,
        get_fill_color=[255, 0, 0],
        get_radius=5000,
    )


@pytest.fixture
def sample_map(sample_layer):
    """Lonboard map for testing."""
    return Map(sample_layer)


@pytest.fixture
def sample_map_with_side_panel(sample_layer):
    """Lonboard map with side panel enabled for testing."""
    return Map(sample_layer, show_side_panel=True)


@pytest.fixture
def sample_map_with_tooltip(sample_layer):
    """Lonboard map with tooltip enabled for testing."""
    return Map(sample_layer, show_tooltip=True, show_side_panel=False)


@pytest.fixture
def sample_map_with_tooltip_and_panel(sample_layer):
    """Lonboard map with both tooltip and side panel enabled for testing."""
    return Map(sample_layer, show_tooltip=True, show_side_panel=True)


@pytest.fixture
def sample_map_with_no_tooltip_or_panel(sample_layer):
    """Lonboard map with both tooltip and side panel disabled for testing."""
    return Map(sample_layer, show_tooltip=False, show_side_panel=False)

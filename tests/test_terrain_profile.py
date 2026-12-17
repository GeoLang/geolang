import sys
from types import SimpleNamespace

import geopandas as gpd
import pytest

from src.agents.tools.terrain_profile import terrain_profile
from tests.geokode_fakes import json_response


def profile_over(monkeypatch, elevations):
    answer = {
        "status": "OK",
        "results": [{"elevation": elevation} for elevation in elevations],
    }
    monkeypatch.setitem(
        sys.modules,
        "requests",
        SimpleNamespace(get=lambda url, timeout=None: json_response(answer)),
    )
    return terrain_profile(
        "59.9, 10.7", "60.3, 10.7", n_samples=10, output_filename="profile"
    )


def test_missing_elevation_is_a_gap_and_gain_sums_the_climbs(monkeypatch, tool_outputs):
    result = profile_over(monkeypatch, [10, 30, None, 20, 50, None, 40, 40, 45, 5])

    assert "min: 5m, max: 50m, mean: 30m" in result
    # up 20, 30 and 5, down 10, 10 and 40
    assert "gain: 55m, loss: 60m" in result
    assert "2 samples have no SRTM elevation" in result
    assert (tool_outputs / "profile.png").exists()
    points = gpd.read_file(tool_outputs / "profile_points.gpkg")
    assert points["elevation_m"].isna().sum() == 2


def test_a_line_with_no_elevation_at_all_is_an_error(monkeypatch, tool_outputs):
    with pytest.raises(ValueError, match="60 degrees north"):
        profile_over(monkeypatch, [None] * 10)

    assert not (tool_outputs / "profile.png").exists()

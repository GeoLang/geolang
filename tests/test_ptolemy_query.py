import sys
from types import SimpleNamespace

import geopandas as gpd
import pytest
from shapely.geometry import Point, mapping

from src.agents.tools.ptolemy_query import ptolemy_query
from tests.geokode_fakes import json_response

PTOLEMY_MAXIMUM_PAGE = 10_000


def fake_ptolemy(feature_count):
    points = [Point(index / 1000, 0) for index in range(feature_count)]

    def get(url, params=None, headers=None, timeout=None):
        limit = min(max(params["limit"], 1), PTOLEMY_MAXIMUM_PAGE)
        if url.endswith("/export/geojson"):
            offset = params.get("offset", 0)
            page = list(enumerate(points))[offset : offset + limit]
            features = [
                {
                    "type": "Feature",
                    "id": f"f-{index}",
                    "properties": {"number": index},
                    "geometry": mapping(point),
                }
                for index, point in page
            ]
            return json_response({"type": "FeatureCollection", "features": features})
        assert url.endswith("/features/bbox"), url
        assert "offset" not in params, "ptolemy refuses an unknown parameter"
        return json_response(
            [
                {
                    "id": f"f-{index}",
                    "properties": {"number": index},
                    "geometry_wkb": list(point.wkb),
                }
                for index, point in enumerate(points[:limit])
            ]
        )

    return SimpleNamespace(get=get)


def query_bbox(**arguments):
    return ptolemy_query(
        "query_bbox",
        branch_id="branch-1",
        min_lon=0,
        min_lat=-1,
        max_lon=90,
        max_lat=1,
        output_filename="parcels",
        **arguments,
    )


def test_an_export_pages_through_the_whole_branch(monkeypatch, tool_outputs):
    monkeypatch.setitem(sys.modules, "requests", fake_ptolemy(12_345))

    result = ptolemy_query("export", branch_id="branch-1", output_filename="parcels")

    assert "Exported 12345 features" in result, result
    assert "there are more features" not in result
    written = gpd.read_file(tool_outputs / "parcels.gpkg")
    assert sorted(written["number"]) == list(range(12_345))


@pytest.mark.parametrize(("held", "more"), [(50, False), (51, True)])
def test_a_limited_export_says_whether_the_branch_has_more(monkeypatch, tool_outputs, held, more):
    monkeypatch.setitem(sys.modules, "requests", fake_ptolemy(held))

    result = ptolemy_query("export", branch_id="branch-1", limit=50, output_filename="parcels")

    assert "Exported 50 features" in result, result
    assert ("there are more features" in result) is more


def test_an_export_over_the_cap_is_refused(monkeypatch, tool_outputs):
    monkeypatch.setitem(ptolemy_query.__globals__, "EXPORT_MAXIMUM_FEATURES", 100)
    monkeypatch.setitem(sys.modules, "requests", fake_ptolemy(101))

    result = ptolemy_query("export", branch_id="branch-1", output_filename="parcels")

    assert result.startswith("ERROR"), result
    assert "more than the 100 features" in result
    assert not (tool_outputs / "parcels.gpkg").exists()


def test_a_bounding_box_returns_everything_in_it(monkeypatch, tool_outputs):
    monkeypatch.setitem(sys.modules, "requests", fake_ptolemy(3_951))

    result = query_bbox()

    assert "Fetched 3951 features" in result, result
    assert "there are more features" not in result


def test_a_limited_bounding_box_says_there_is_more(monkeypatch, tool_outputs):
    monkeypatch.setitem(sys.modules, "requests", fake_ptolemy(51))

    result = query_bbox(limit=50)

    assert "Fetched 50 features" in result, result
    assert "there are more features" in result


def test_a_bounding_box_past_one_request_is_refused(monkeypatch, tool_outputs):
    monkeypatch.setitem(sys.modules, "requests", fake_ptolemy(PTOLEMY_MAXIMUM_PAGE + 1))

    result = query_bbox()

    assert result.startswith("ERROR"), result
    assert "smaller box" in result
    assert not (tool_outputs / "parcels.gpkg").exists()

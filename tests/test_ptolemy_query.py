import sys
from types import SimpleNamespace

import geopandas as gpd
import pytest
from shapely.geometry import Point, mapping

from src.agents.tools.ptolemy_query import ptolemy_query
from tests.geokode_fakes import json_response

PTOLEMY_MAXIMUM_PAGE = 10_000


CREDIT = "Contains information licensed under the licence"


def fake_ptolemy(feature_count, attribution=CREDIT, metadata_status=200):
    points = [Point(index / 1000, 0) for index in range(feature_count)]

    def get(url, params=None, headers=None, timeout=None):
        if url.endswith("/api/v1/branches/branch-1"):
            return json_response({"id": "branch-1", "dataset_id": "dataset-1"})
        if url.endswith("/api/v1/datasets/dataset-1/metadata"):
            response = json_response({"attribution": attribution}, metadata_status)
            if metadata_status >= 400:

                def refuse():
                    raise ConnectionError(f"metadata answered {metadata_status}")

                response.raise_for_status = refuse
            return response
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


def export(**arguments):
    return ptolemy_query(
        "export", branch_id="branch-1", output_filename="parcels", **arguments
    )


@pytest.mark.parametrize("query", [export, query_bbox])
def test_every_row_of_a_written_file_has_the_dataset_and_its_credit(monkeypatch, tool_outputs, query):
    monkeypatch.setitem(sys.modules, "requests", fake_ptolemy(3))

    query()

    written = gpd.read_file(tool_outputs / "parcels.gpkg")
    assert list(written["ptolemy_attribution"]) == [CREDIT] * 3
    assert list(written["ptolemy_dataset_id"]) == ["dataset-1"] * 3


@pytest.mark.parametrize("query", [export, query_bbox])
def test_a_dataset_without_a_credit_adds_no_credit_column(monkeypatch, tool_outputs, query):
    monkeypatch.setitem(sys.modules, "requests", fake_ptolemy(3, attribution=None))

    query()

    written = gpd.read_file(tool_outputs / "parcels.gpkg")
    assert "ptolemy_attribution" not in written.columns
    assert list(written["ptolemy_dataset_id"]) == ["dataset-1"] * 3


@pytest.mark.parametrize("query", [export, query_bbox])
def test_a_credit_that_cannot_be_read_writes_no_file(monkeypatch, tool_outputs, query):
    monkeypatch.setitem(sys.modules, "requests", fake_ptolemy(3, metadata_status=503))

    with pytest.raises(ConnectionError, match="metadata answered 503"):
        query()

    assert not (tool_outputs / "parcels.gpkg").exists()


PUBLISHED = {
    "id": "dataset-1",
    "name": "parcels",
    "description": "Toronto property boundaries",
    "license": "Open Government Licence – Toronto",
    "license_url": "https://open.toronto.ca/open-data-licence/",
    "attribution": "Contains information licensed under the licence",
    "version": "2026-12-22",
    "published_at": "2026-12-22T15:04:05.123456Z",
    "coverage": [-79.6393, 43.581, -79.1155, 43.8554],
    "feature_count": 498569,
    "geometry_type": "multipolygon",
    "visibility": "public",
    "branch_id": "branch-1",
    "changed_since_version": True,
}


def fake_catalog(listings):
    asked = []

    def get(url, params=None, headers=None, timeout=None):
        assert url.endswith("/api/v1/catalog/search"), url
        asked.append(params)
        return json_response(listings)

    return SimpleNamespace(get=get, asked=asked)


def test_a_search_sends_the_words_and_the_box_and_names_the_terms(monkeypatch):
    ptolemy = fake_catalog([PUBLISHED])
    monkeypatch.setitem(sys.modules, "requests", ptolemy)

    result = ptolemy_query(
        "search_datasets",
        search="toronto parcels",
        min_lon=-79.5,
        min_lat=43.6,
        max_lon=-79.3,
        max_lat=43.7,
    )

    assert ptolemy.asked == [
        {"q": "toronto parcels", "limit": 200, "bbox": "-79.5,43.6,-79.3,43.7"}
    ]
    assert "branch_id=branch-1" in result
    assert "498,569 multipolygon features, version 2026-12-22, edited since" in result
    assert PUBLISHED["license_url"] in result
    assert PUBLISHED["attribution"] in result


def test_a_full_page_of_a_search_past_the_maximum_says_there_may_be_more(monkeypatch):
    ptolemy = fake_catalog([PUBLISHED] * 200)
    monkeypatch.setitem(sys.modules, "requests", ptolemy)

    result = ptolemy_query("search_datasets", limit=1000)

    assert ptolemy.asked == [{"q": "", "limit": 200}]
    assert "There may be more" in result


def test_a_search_with_part_of_a_box_is_refused(monkeypatch):
    ptolemy = fake_catalog([PUBLISHED])
    monkeypatch.setitem(sys.modules, "requests", ptolemy)

    assert ptolemy_query("search_datasets", min_lon=-79.5).startswith("ERROR")
    assert ptolemy.asked == []


def test_a_search_that_matches_nothing_says_so(monkeypatch):
    monkeypatch.setitem(sys.modules, "requests", fake_catalog([]))

    assert ptolemy_query("search_datasets", search="atlantis") == "No published dataset matches."

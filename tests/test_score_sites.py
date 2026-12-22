import sys
from types import SimpleNamespace

import geopandas as gpd
import numpy as np
import pyproj
import pytest
from osmnx._errors import InsufficientResponseError
from shapely.geometry import Point, box

from src.agents.tools._population import GHSL_SOURCE
from src.agents.tools.score_sites import score_sites
from tests.test_tools import _write_pop_raster
from tests.test_trade_area import _fake_opentopodata

LAT, LON = 52.6369, -1.1398
SOUTH_SITE = Point(LON, LAT)
NORTH_SITE = Point(LON, LAT + 0.05)
SITES = f"{SOUTH_SITE.y}, {SOUTH_SITE.x}; {NORTH_SITE.y}, {NORTH_SITE.x}"
NO_MATCH = InsufficientResponseError(
    "No matching features. Check query location, tags, and log."
)


def fake_osmnx(answer):
    polygons = []

    def features_from_polygon(polygon, tags=None):
        polygons.append(polygon)
        if isinstance(answer, Exception):
            raise answer
        return answer

    return SimpleNamespace(
        polygons=polygons,
        features_from_polygon=features_from_polygon,
        settings=SimpleNamespace(timeout=180, overpass_rate_limit=True),
    )


def read_scores(outputs):
    rows = gpd.read_file(outputs / "scores.gpkg")
    return rows.set_index(rows["lat"].gt(LAT + 0.01).map({True: "north", False: "south"}))


@pytest.fixture
def supermarkets():
    return gpd.GeoDataFrame(
        {"shop": ["supermarket", "supermarket"]},
        geometry=[Point(LON + 0.001, LAT), Point(LON, LAT + 0.002)],
        crs="EPSG:4326",
    )


def test_population_is_the_people_within_two_kilometres(monkeypatch, tool_outputs, tmp_path):
    monkeypatch.setitem(sys.modules, "osmnx", fake_osmnx(NO_MATCH))
    size = 200
    people_per_cell = np.where(np.arange(size)[:, None] < 85, 30.0, 10.0)
    transform = _write_pop_raster(tmp_path / "ghsl_pop.tif", value=people_per_cell, size=size)

    result = score_sites(sites=SITES, criteria="population", output_filename="scores")

    columns, rows = np.meshgrid(np.arange(size), np.arange(size))
    longitudes, latitudes = transform * (columns + 0.5, rows + 0.5)
    ellipsoid = pyproj.Geod(ellps="WGS84")
    people = np.broadcast_to(people_per_cell, (size, size))
    expected = {}
    for name, site in (("south", SOUTH_SITE), ("north", NORTH_SITE)):
        _, _, distances = ellipsoid.inv(
            np.full(people.shape, site.x), np.full(people.shape, site.y), longitudes, latitudes
        )
        expected[name] = people[distances <= 2000].sum()

    scores = read_scores(tool_outputs)
    assert expected["north"] > 2 * expected["south"] > 0
    assert scores["population_raw"].to_dict() == pytest.approx(expected, rel=0.03), result
    assert scores["population_score"].to_dict() == {"north": 100, "south": 0}


def test_a_failed_overpass_request_is_not_a_competition_score(
    monkeypatch, tool_outputs
):
    failing = fake_osmnx(ConnectionError("Overpass answered 504"))
    monkeypatch.setitem(sys.modules, "osmnx", failing)
    # elevation puts the north site second
    elevations = SimpleNamespace(
        get=lambda url, **kwargs: SimpleNamespace(
            status_code=200,
            json=lambda: {"status": "OK", "results": [{"elevation": 80}, {"elevation": 5}]},
        )
    )
    monkeypatch.setitem(sys.modules, "requests", elevations)

    result = score_sites(
        sites=SITES,
        criteria="competition,flood_risk",
        competition_type="supermarkets",
        output_filename="scores",
    )

    assert "competition is left out of every total" in result, result
    assert "Overpass answered 504" in result
    scores = read_scores(tool_outputs)
    assert scores["rank"].to_dict() == {"south": 1, "north": 2}
    assert scores["competition_raw"].isna().all()
    # the viewer reranks by every *_score column
    assert "competition_score" not in scores.columns


def test_no_competitors_at_all_is_a_count_of_zero(monkeypatch, tool_outputs, supermarkets):
    monkeypatch.setitem(sys.modules, "osmnx", fake_osmnx(supermarkets))

    result = score_sites(
        sites=SITES,
        criteria="competition",
        competition_type="supermarkets",
        output_filename="scores",
    )

    assert "left out" not in result, result
    scores = read_scores(tool_outputs)
    assert scores["competition_raw"].to_dict() == {"south": 2, "north": 0}
    assert scores["rank"].to_dict() == {"south": 2, "north": 1}


def test_an_unreadable_overpass_answer_is_not_a_count_of_zero(monkeypatch, tool_outputs):
    unreadable = InsufficientResponseError("'overpass-api.de' responded: 200 OK <html>")
    monkeypatch.setitem(sys.modules, "osmnx", fake_osmnx(unreadable))

    result = score_sites(
        sites=SITES,
        criteria="competition",
        competition_type="supermarkets",
        output_filename="scores",
    )

    assert "No site could be ranked" in result, result
    assert not (tool_outputs / "scores.gpkg").exists()


def test_a_missing_elevation_is_not_sea_level(monkeypatch, tool_outputs):
    monkeypatch.setitem(sys.modules, "osmnx", fake_osmnx(NO_MATCH))
    refused = SimpleNamespace(get=lambda url, **kwargs: SimpleNamespace(status_code=429))
    monkeypatch.setitem(sys.modules, "requests", refused)

    result = score_sites(sites=SITES, criteria="flood_risk", output_filename="scores")

    assert "No site could be ranked" in result, result
    assert "flood_risk is left out" in result


def test_green_space_is_the_share_of_the_kilometre_around_the_site(monkeypatch, tool_outputs):
    # the park covers everything east of the site, the garden is inside it
    greens = gpd.GeoDataFrame(
        {"leisure": ["park", "garden"]},
        geometry=[
            box(LON, LAT - 0.02, LON + 0.4, LAT + 0.02),
            box(LON + 0.001, LAT - 0.002, LON + 0.005, LAT + 0.002),
        ],
        crs="EPSG:4326",
    )
    monkeypatch.setitem(sys.modules, "osmnx", fake_osmnx(greens))

    score_sites(sites=SITES, criteria="green_space", output_filename="scores")

    scores = read_scores(tool_outputs)
    assert scores.loc["south", "green_space_raw"] == pytest.approx(50, abs=0.2)
    assert scores.loc["north", "green_space_raw"] == 0


def test_a_place_with_two_matching_tags_is_counted_once(monkeypatch, tool_outputs):
    places = gpd.GeoDataFrame(
        [
            {"amenity": "cafe", "shop": "coffee"},
            {"amenity": "restaurant"},
            {"shop": "books"},
            {"highway": "bus_stop", "public_transport": "platform"},
            {"railway": "station", "public_transport": "station"},
        ],
        geometry=[Point(LON, LAT)] * 5,
        crs="EPSG:4326",
    )
    monkeypatch.setitem(sys.modules, "osmnx", fake_osmnx(places))

    score_sites(sites=SITES, criteria="amenities,transport", output_filename="scores")

    scores = read_scores(tool_outputs)
    assert scores["amenities_raw"].to_dict() == {"south": 3, "north": 0}
    assert scores["transport_raw"].to_dict() == {"south": 2, "north": 0}


@pytest.mark.parametrize(
    ("criteria", "refusal"),
    [
        ("flood_risk,parking", "No such criteria: parking"),
        ("flood_risk,competition", "needs competition_type"),
    ],
)
def test_a_criterion_that_cannot_be_scored_is_refused(
    monkeypatch, tool_outputs, criteria, refusal
):
    monkeypatch.setitem(sys.modules, "osmnx", fake_osmnx(NO_MATCH))
    monkeypatch.setitem(sys.modules, "requests", _fake_opentopodata([]))

    assert refusal in score_sites(sites=SITES, criteria=criteria)


def test_one_overpass_query_covers_every_nearby_site(
    monkeypatch, tool_outputs, supermarkets
):
    osmnx = fake_osmnx(supermarkets)
    monkeypatch.setitem(sys.modules, "osmnx", osmnx)
    far_away = "40.7484, -73.9857"

    score_sites(
        sites=f"{SITES}; {far_away}",
        criteria="competition",
        competition_type="supermarkets",
        output_filename="scores",
    )

    west, east = osmnx.polygons
    assert west.contains(Point(-73.9857, 40.7484))
    assert not west.contains(SOUTH_SITE)
    # osmnx swaps a multipolygon for its convex hull
    assert east.geom_type == "Polygon"
    assert east.contains(SOUTH_SITE)
    assert east.contains(NORTH_SITE)
    assert east.area < 0.6 * east.envelope.area


def fake_itinera(reach_degrees):
    asked = []

    def get(url, params, timeout):
        asked.append((url, params["max_seconds"], params["profile"]))
        south, north = params["lat"] - reach_degrees, params["lat"] + reach_degrees
        west, east = params["lon"] - reach_degrees, params["lon"] + reach_degrees
        answer = {
            "reachable_nodes": 40 if reach_degrees else 1,
            "boundary": [[south, west], [south, east], [north, east], [north, west]],
        }
        return SimpleNamespace(ok=True, json=lambda: answer)

    return SimpleNamespace(asked=asked, get=get)


def test_a_travel_time_replaces_both_distances(monkeypatch, tool_outputs, tmp_path):
    itinera = fake_itinera(reach_degrees=0.025)
    monkeypatch.setenv("ITINERA_URL", "http://itinera.test")
    monkeypatch.setitem(sys.modules, "requests", itinera)
    # 1.7 km and 5 km from the south site
    cafes = gpd.GeoDataFrame(
        {"amenity": ["cafe", "cafe"]},
        geometry=[Point(LON, LAT - 0.015), Point(LON, LAT - 0.045)],
        crs="EPSG:4326",
    )
    monkeypatch.setitem(sys.modules, "osmnx", fake_osmnx(cafes))
    _write_pop_raster(tmp_path / "ghsl_pop.tif", value=10.0, size=200)
    request = {
        "sites": SITES,
        "criteria": "population,competition",
        "weights": "2,1",
        "competition_type": "cafes",
        "output_filename": "scores",
    }

    score_sites(**request)
    by_distance = read_scores(tool_outputs)
    assert itinera.asked == []
    assert by_distance["competition_raw"].to_dict() == {"south": 0, "north": 0}
    assert "minutes" not in by_distance.columns

    result = score_sites(**request, minutes=10)
    by_drive = read_scores(tool_outputs)
    assert itinera.asked == [("http://itinera.test/isochrone", 600, "car")] * 2
    assert by_drive["competition_raw"].to_dict() == {"south": 1, "north": 0}
    for site in ("south", "north"):
        people_by_distance = by_distance.loc[site, "population_raw"]
        assert by_drive.loc[site, "population_raw"] > 1.15 * people_by_distance > 0
    assert set(by_drive["minutes"]) == {10}
    assert set(by_drive["mode"]) == {"driving"}
    assert set(by_drive["population_source"]) == {GHSL_SOURCE}
    assert set(by_drive["competition_type"]) == {"cafes"}
    assert "competitors_path" not in by_drive.columns
    assert "Weights: population 2, competition 1" in result
    assert "10 minute driving area" in result
    south_people = f"population {by_drive.loc['south', 'population_raw']:,.0f} "
    assert south_people in result


def test_a_site_with_no_travel_area_stops_the_ranking(monkeypatch, tool_outputs):
    monkeypatch.setenv("ITINERA_URL", "http://itinera.test")
    monkeypatch.setitem(sys.modules, "requests", fake_itinera(reach_degrees=0))

    result = score_sites(
        sites=SITES, criteria="population", minutes=10, output_filename="scores"
    )

    assert "No 10 minute driving area came back" in result
    assert not (tool_outputs / "scores.gpkg").exists()

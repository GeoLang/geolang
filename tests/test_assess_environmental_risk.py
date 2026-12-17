"""Which geokode hit anchors an environmental risk assessment, and what it measures."""

import sys
from types import SimpleNamespace

import geopandas as gpd
import pandas as pd
import pyproj
import pytest
from shapely.geometry import Point, box

from src.agents.tools.assess_environmental_risk import (
    assess_environmental_risk,
    pinned_geocode_hit,
)
from tests.geokode_fakes import geokode_hit, json_response

LAT, LON = 51.5, -0.12
PLACE = f"{LAT}, {LON}"
ELLIPSOID = pyproj.Geod(ellps="WGS84")

AMSTERDAM_HITS = [
    geokode_hit(52.3730, 4.8924, osm_type="relation", osm_id=271110, confidence=0.97, display_name="Amsterdam, Noord-Holland, Nederland"),
    geokode_hit(-37.836, 77.554, osm_type="relation", osm_id=2226734, confidence=0.81, display_name="Île Amsterdam"),
    geokode_hit(42.9362, -74.1905, osm_type="relation", osm_id=174846, confidence=0.74, display_name="City of Amsterdam, New York"),
]


def test_the_first_hit_wins_over_the_ones_ranked_below_it():
    assert pinned_geocode_hit(AMSTERDAM_HITS)["display_name"].startswith("Amsterdam, Noord-Holland")


def test_equally_ranked_hits_pick_the_same_one_whatever_their_order():
    twins = [
        geokode_hit(1.0, 1.0, osm_type="node", osm_id=20, confidence=0.5),
        geokode_hit(2.0, 2.0, osm_type="node", osm_id=10, confidence=0.5),
        geokode_hit(3.0, 3.0, osm_type="node", osm_id=30, confidence=0.4),
    ]

    assert pinned_geocode_hit(twins)["osm_id"] == 10
    assert pinned_geocode_hit(list(reversed(twins[:2])) + twins[2:])["osm_id"] == 10


class _FakeOsmnx:
    def __init__(self, features):
        self.features = features
        self.searched = []
        self.settings = SimpleNamespace(requests_timeout=180)

    def features_from_polygon(self, polygon, tags=None):
        self.searched.append(polygon)
        if isinstance(self.features, Exception):
            raise self.features
        return self.features


@pytest.fixture
def high_ground(monkeypatch):
    def get(url, timeout=None):
        locations = url.split("locations=")[1].split("|")
        return json_response({"status": "OK", "results": [{"elevation": 60.0}] * len(locations)})

    monkeypatch.setitem(sys.modules, "requests", SimpleNamespace(get=get))


def features(tags, geometries):
    return gpd.GeoDataFrame(tags, geometry=geometries, crs="EPSG:4326")


def block_east_of_the_place(metres):
    west, _, _ = ELLIPSOID.fwd(LON, LAT, 90, metres)
    return box(west, LAT - 0.001, west + 0.01, LAT + 0.001)


@pytest.mark.parametrize(("metres", "label"), [(150, "VERY HIGH"), (900, "MODERATE")])
def test_the_distance_to_industry_is_metres_on_the_ground(
    monkeypatch, tool_outputs, high_ground, metres, label
):
    works = features({"landuse": ["industrial"]}, [block_east_of_the_place(metres)])
    osmnx = _FakeOsmnx(works)
    monkeypatch.setitem(sys.modules, "osmnx", osmnx)

    assess_environmental_risk(PLACE, radius_km=0.5, output_filename="risk")

    row = gpd.read_file(tool_outputs / "risk.gpkg").iloc[0]
    assert row["industrial_dist_m"] == pytest.approx(metres, abs=1)
    assert row["pollution_label"] == label
    # the industry band reaches 1000 m, past the 0.5 km radius
    assert osmnx.searched[0].intersects(works.geometry.iloc[0])


@pytest.mark.parametrize("from_polygon", [True, False])
def test_green_share_is_of_the_assessed_area(
    monkeypatch, tool_outputs, high_ground, from_polygon
):
    area = box(LON - 0.05, LAT - 0.03, LON + 0.05, LAT + 0.03)
    gpd.GeoDataFrame(geometry=[area], crs="EPSG:4326").to_file(
        tool_outputs / "isochrone.gpkg", driver="GPKG"
    )
    # the park covers everything east of the place, the garden and the wood are in it
    park = box(LON, LAT - 0.5, LON + 1, LAT + 0.5)
    garden = box(LON + 0.001, LAT, LON + 0.01, LAT + 0.01)
    wood = box(LON + 0.005, LAT - 0.01, LON + 0.015, LAT + 0.005)
    greens = features(
        {"leisure": ["park", "garden", None], "landuse": [None, None, "forest"]},
        [park, garden, wood],
    )
    osmnx = _FakeOsmnx(greens)
    monkeypatch.setitem(sys.modules, "osmnx", osmnx)

    assess_environmental_risk(
        PLACE,
        radius_km=1.5,
        polygon_path="isochrone.gpkg" if from_polygon else None,
        output_filename="risk",
    )

    row = gpd.read_file(tool_outputs / "risk.gpkg").iloc[0]
    assert row["green_pct"] == pytest.approx(50, abs=0.2)
    assert osmnx.searched[0].contains(Point(LON + 0.049, LAT + 0.029)) == from_polygon


def test_parts_overpass_did_not_answer_are_left_out_of_the_overall(
    monkeypatch, tool_outputs, high_ground
):
    monkeypatch.setitem(sys.modules, "osmnx", _FakeOsmnx(ConnectionError("Overpass answered 504")))

    result = assess_environmental_risk(PLACE, output_filename="risk")

    row = gpd.read_file(tool_outputs / "risk.gpkg").iloc[0]
    for column in ("pollution_score", "noise_score", "green_score", "green_pct", "industrial_count"):
        assert pd.isna(row[column]), column
    assert row["pollution_label"] == row["noise_label"] == row["green_label"] == "UNKNOWN"
    assert row["overall_risk"] == row["flood_score"]
    assert "Pollution:    not measured" in result, result
    assert "Overpass answered 504" in result

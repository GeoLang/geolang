import math
import sys

import geopandas as gpd
import pyproj
import pytest
from fastapi.testclient import TestClient
from shapely.geometry import GeometryCollection, LineString, MultiPolygon, Point, Polygon, box

from src.agents.tools.get_admin_boundary import get_admin_boundary
from src.api import server
from src.core.geodesic import circle_around, geodesic_area_km2, geodesic_length_km, percent_covered
from tests.geokode_fakes import fake_platform, geokode_hit, overpass_way

SEMI_MAJOR_KM = 6378.137
SEMI_MINOR_KM = 6356.752314245
ECCENTRICITY = math.sqrt(1 - (SEMI_MINOR_KM / SEMI_MAJOR_KM) ** 2)

WEST, SOUTH, EAST, NORTH = -1.2, 52.6, -1.0, 52.7


def box_area_km2(west, south, east, north):
    """The closed form area between two parallels and two meridians."""

    def zone(latitude):
        sine = math.sin(math.radians(latitude))
        return sine / (1 - (ECCENTRICITY * sine) ** 2) + math.atanh(ECCENTRICITY * sine) / ECCENTRICITY

    return SEMI_MINOR_KM**2 * math.radians(east - west) / 2 * (zone(north) - zone(south))


@pytest.mark.parametrize("south", [0.0, 52.6, -75.0])
def test_an_area_is_the_one_on_the_ground_at_any_latitude(south):
    square = box(10, south, 10.1, south + 0.1)

    assert geodesic_area_km2(square) == pytest.approx(
        box_area_km2(10, south, 10.1, south + 0.1), rel=1e-4
    )
    assert geodesic_area_km2(square.reverse()) == pytest.approx(geodesic_area_km2(square))


def test_an_area_leaves_out_holes_and_adds_up_parts():
    outer, hole, island = box(0, 0, 1, 1), box(0.2, 0.2, 0.4, 0.4), box(2, 0, 2.5, 0.5)
    with_hole = Polygon(outer.exterior.coords, [hole.exterior.coords])
    parts = GeometryCollection([MultiPolygon([with_hole, island]), Point(9, 9)])

    expected = box_area_km2(0, 0, 1, 1) - box_area_km2(0.2, 0.2, 0.4, 0.4) + box_area_km2(2, 0, 2.5, 0.5)
    assert geodesic_area_km2(parts) == pytest.approx(expected, rel=1e-4)
    assert geodesic_area_km2(Polygon()) == 0


def test_a_length_counts_lines_only():
    degree_of_equator_km = 2 * math.pi * SEMI_MAJOR_KM / 360
    mixed = GeometryCollection([LineString([(0, 0), (2, 0)]), box(0, 0, 1, 1)])

    assert geodesic_length_km(mixed) == pytest.approx(2 * degree_of_equator_km, rel=1e-6)


def test_a_circle_has_its_radius_on_the_ground():
    circle = circle_around(24.9, 60.2, 2000)

    ellipsoid = pyproj.Geod(ellps="WGS84")
    distances = [ellipsoid.inv(24.9, 60.2, x, y)[2] for x, y in circle.exterior.coords]
    assert min(distances) == pytest.approx(2000, abs=1)
    assert max(distances) == pytest.approx(2000, abs=1)


def test_ground_under_two_polygons_is_covered_once():
    area = box(0, 0, 1, 1)
    park_past_the_edge, garden_in_the_park = box(0.5, -1, 3, 2), box(0.6, 0.2, 0.9, 0.8)
    green = gpd.GeoSeries([park_past_the_edge, garden_in_the_park, Point(0.1, 0.1)], crs="EPSG:4326")

    assert percent_covered(area, green) == pytest.approx(50, abs=0.01)
    assert percent_covered(area, gpd.GeoSeries([], crs="EPSG:4326")) == 0


def test_an_admin_boundary_reports_its_area_on_the_ground(monkeypatch, tool_outputs, geokode_env):
    ring = [(WEST, SOUTH), (EAST, SOUTH), (EAST, NORTH), (WEST, NORTH), (WEST, SOUTH)]
    relation = {
        "type": "relation",
        "id": 2,
        "tags": {"type": "boundary", "boundary": "administrative"},
        "members": [overpass_way("outer", *ring)],
    }
    hit = geokode_hit(SOUTH, WEST, name="Leicester", kind="boundary", osm_type="relation", osm_id=2)
    platform = fake_platform(lambda query: [hit], overpass_elements=[relation])
    monkeypatch.setitem(sys.modules, "requests", platform)

    result = get_admin_boundary("Leicester", output_filename="boundary")

    assert f"retrieved: {box_area_km2(WEST, SOUTH, EAST, NORTH):.1f} km²" in result, result


def test_stats_reports_a_polygon_layer_s_area_on_the_ground(tool_outputs):
    districts = gpd.GeoDataFrame(
        geometry=[box(WEST, SOUTH, EAST, NORTH), box(WEST, NORTH, EAST, NORTH + 0.1)],
        crs="EPSG:4326",
    )
    districts.to_crs("EPSG:27700").to_file(tool_outputs / "districts.gpkg", driver="GPKG")

    response = TestClient(server.app).get("/stats/districts.gpkg")

    assert response.status_code == 200
    assert response.json()["area_km2"] == pytest.approx(
        box_area_km2(WEST, SOUTH, EAST, NORTH + 0.1), rel=1e-3
    )

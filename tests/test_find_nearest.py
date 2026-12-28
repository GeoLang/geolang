import pathlib
import sys
from types import SimpleNamespace

import geopandas as gpd
import pytest
from pyproj import Geod
from shapely.geometry import Point, box

from src.agents.tools.find_nearest import find_nearest
from src.core import utils
from tests.geokode_fakes import json_response

LAT, LON = 43.65, -79.38  # Toronto
SCHOOL = (LON, LAT)
FAR_SCHOOL = (LON + 0.2, LAT)
STOPS = {
    "close": (LON + 0.001, LAT),
    "farther": (LON, LAT + 0.01),
    "farthest": (LON - 0.05, LAT),
}


def ground_metres(one, other):
    return Geod(ellps="WGS84").inv(*one, *other)[2]


@pytest.fixture
def outputs(tmp_path, monkeypatch):
    monkeypatch.setenv("TOOL_EXEC_DIR", str(tmp_path))
    monkeypatch.setattr(utils, "EXEC_DIR", str(tmp_path))
    monkeypatch.setattr(utils, "OUTPUTS_ROOT", str(tmp_path / "outputs"))
    monkeypatch.setattr(utils, "USER_DATA_ROOT", tmp_path / "user_data")
    directory = pathlib.Path(utils.caller_outputs_dir())
    half = 0.0005
    gpd.GeoDataFrame(
        {"name": ["school", "far school"]},
        geometry=[
            box(lon - half, lat - half, lon + half, lat + half)
            for lon, lat in (SCHOOL, FAR_SCHOOL)
        ],
        crs="EPSG:4326",
    ).to_file(directory / "schools.gpkg", driver="GPKG")
    gpd.GeoDataFrame(
        {"name": list(STOPS)},
        geometry=[Point(position) for position in STOPS.values()],
        crs="EPSG:4326",
    ).to_file(directory / "stops.gpkg", driver="GPKG")
    return directory


def test_each_origin_gets_its_k_nearest_targets_in_order(outputs):
    find_nearest("schools.gpkg", "stops.gpkg", k=2, output_filename="near")

    rows = gpd.read_file(outputs / "near.gpkg")
    school = rows[rows["name"] == "school"]
    assert school["nearest_name"].tolist() == ["close", "farther"]
    assert school["distance_m"].tolist() == pytest.approx(
        [ground_metres(SCHOOL, STOPS["close"]), ground_metres(SCHOOL, STOPS["farther"])],
        rel=0.001,
    )
    assert len(rows) == 4
    # the origin keeps its own shape, not the centre the distance is measured from
    assert set(rows.geometry.geom_type) == {"Polygon"}


def test_an_origin_with_no_target_in_range_is_left_out_and_counted(outputs):
    reply = find_nearest(
        "schools.gpkg", "stops.gpkg", max_distance_km=2, output_filename="near"
    )

    assert gpd.read_file(outputs / "near.gpkg")["name"].tolist() == ["school"]
    assert "1 origins have no target within 2km" in reply


def test_more_neighbours_than_targets_returns_every_target_once(outputs):
    find_nearest("schools.gpkg", "stops.gpkg", k=10, output_filename="near")

    rows = gpd.read_file(outputs / "near.gpkg")
    assert sorted(rows[rows["name"] == "school"]["nearest_name"]) == sorted(STOPS)


def test_nothing_is_saved_when_no_origin_has_a_target_in_range(outputs):
    reply = find_nearest(
        "schools.gpkg", "stops.gpkg", max_distance_km=0.01, output_filename="near"
    )

    assert "nothing was saved" in reply
    assert not (outputs / "near.gpkg").exists()


def test_a_second_search_keeps_the_first_ones_columns(outputs):
    find_nearest("schools.gpkg", "stops.gpkg", output_filename="near")

    reply = find_nearest("near.gpkg", "schools.gpkg", output_filename="near")

    assert "'distance_m_2' and 'distance_km_2'" in reply
    rows = gpd.read_file(outputs / "near.gpkg").set_index("name")
    assert rows.loc["school", "nearest_name"] == "close"
    assert rows.loc["school", "nearest_name_2"] == "school"
    assert rows.loc["school", "distance_m"] > 0
    assert rows.loc["school", "distance_m_2"] == 0


def fake_itinera(monkeypatch, assignments, status=200):
    asked = []

    def post(url, json, timeout):
        asked.append((url, json))
        body = {"assignments": assignments} if status == 200 else {"error": "too far from a road"}
        return json_response(body, status)

    monkeypatch.setenv("ITINERA_URL", "http://itinera:3000")
    monkeypatch.setitem(sys.modules, "requests", SimpleNamespace(post=post))
    return asked


def test_the_nearest_by_road_is_not_the_nearest_in_a_straight_line(outputs, monkeypatch):
    asked = fake_itinera(
        monkeypatch, [{"demand_index": 0, "facility_index": 1, "duration_s": 150.0}]
    )

    reply = find_nearest(
        "schools.gpkg", "stops.gpkg", travel_mode="walking", output_filename="near"
    )

    [(url, body)] = asked
    assert url == "http://itinera:3000/network/closest-facility"
    assert body["profile"] == "pedestrian"
    assert body["demand_points"][0]["lat"] == pytest.approx(LAT, abs=1e-6)
    rows = gpd.read_file(outputs / "near.gpkg")
    assert rows["nearest_name"].tolist() == ["farther"]
    assert rows["travel_minutes"].tolist() == [2.5]
    assert "distance_m" not in rows
    assert "1 origins reach no target by road" in reply


def test_a_refusal_by_itinera_is_reported(outputs, monkeypatch):
    fake_itinera(monkeypatch, [], status=400)

    with pytest.raises(ValueError, match="too far from a road"):
        find_nearest("schools.gpkg", "stops.gpkg", travel_mode="driving")


def test_by_road_there_is_only_one_nearest(outputs):
    reply = find_nearest("schools.gpkg", "stops.gpkg", k=3, travel_mode="driving")

    assert reply.startswith("ERROR")

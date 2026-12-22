import math
import sys
from types import SimpleNamespace

import geopandas as gpd
import pytest
from pyproj import Geod
from shapely.geometry import Point, mapping

from src.agents.tools.calculate_isochrones import calculate_isochrones
from src.agents.tools.trade_area import trade_area
from tests.geokode_fakes import fake_platform, geokode_hit, json_response

LAT, LON = 52.6369, -1.1398
SQUARE = [
    [LAT, LON],
    [LAT, LON + 0.004],
    [LAT + 0.003, LON + 0.004],
    [LAT + 0.003, LON],
]
STRAIGHT_ROAD = [[LAT, LON], [LAT + 0.003, LON + 0.004]]


@pytest.fixture
def serve_itinera(monkeypatch, geokode_env):
    def serve(answer_for_seconds, valhalla=None):
        def get(url, params=None, **kwargs):
            return answer_for_seconds(params["max_seconds"])

        monkeypatch.setenv("ITINERA_URL", "http://itinera.test")
        platform = fake_platform(
            lambda query: [geokode_hit(LAT, LON)],
            others=SimpleNamespace(get=get, post=valhalla),
        )
        monkeypatch.setitem(sys.modules, "requests", platform)

    return serve


def test_a_band_itinera_fails_on_sends_every_band_to_valhalla(tool_outputs, serve_itinera):
    def itinera(seconds):
        if seconds == 300:
            return json_response({"error": "overloaded"}, status_code=503)
        return json_response({"reachable_nodes": 40, "boundary": SQUARE})

    def valhalla(url, json=None, **kwargs):
        features = [
            {
                "type": "Feature",
                "properties": {"contour": contour["time"]},
                "geometry": mapping(Point(LON, LAT).buffer(contour["time"] / 1000)),
            }
            for contour in json["contours"]
        ]
        return json_response({"type": "FeatureCollection", "features": features})

    serve_itinera(itinera, valhalla)

    result = calculate_isochrones(
        "Leicester", travel_mode="driving", time_minutes="5,10", output_filename="reach"
    )

    assert "(5, 10 min)" in result
    bands = gpd.read_file(tool_outputs / "reach.gpkg")
    assert sorted(bands["minutes"]) == [5, 10]
    assert set(bands["road_detail"]) == {"valhalla"}


@pytest.mark.parametrize(
    ("travel_mode", "boundary", "widened_by_metres"),
    [
        ("walking", SQUARE, 80),
        ("walking", STRAIGHT_ROAD, 80),
        ("driving", SQUARE, 0),
        ("driving", STRAIGHT_ROAD, 100),
    ],
)
def test_walks_and_single_roads_are_widened_and_drives_are_not(
    tool_outputs, serve_itinera, travel_mode, boundary, widened_by_metres
):
    serve_itinera(
        lambda seconds: json_response({"reachable_nodes": 6, "boundary": boundary})
    )

    trade_area(
        sites=f"{LAT}, {LON}",
        travel_mode=travel_mode,
        minutes=5,
        anchors="",
        output_filename="reach",
    )

    latitudes, longitudes = zip(*boundary)
    area, perimeter = Geod(ellps="WGS84").polygon_area_perimeter(longitudes, latitudes)
    # the area of a convex shape widened on every side
    expected_square_metres = (
        abs(area)
        + perimeter * widened_by_metres
        + math.pi * widened_by_metres**2
    )
    bands = gpd.read_file(tool_outputs / "reach.gpkg")
    assert bands.to_crs("EPSG:32630").area.iloc[0] == pytest.approx(
        expected_square_metres, rel=0.01
    )
    assert bands["area_km2"].iloc[0] > 0


def test_a_band_with_too_few_nodes_is_an_error(tool_outputs, serve_itinera):
    def itinera(seconds):
        nodes = 2 if seconds == 60 else 40
        return json_response({"reachable_nodes": nodes, "boundary": SQUARE[:nodes]})

    serve_itinera(itinera)

    with pytest.raises(ValueError, match="no walking area came back for 1 minutes"):
        calculate_isochrones("Leicester", time_minutes="1,5", output_filename="reach")
    with pytest.raises(ValueError, match="no walking trade area came back"):
        trade_area(sites=f"{LAT}, {LON}", travel_mode="walking", minutes=1, anchors="")

    assert list(tool_outputs.glob("*.gpkg")) == []

import sys
from types import SimpleNamespace

import geopandas as gpd
import pytest
from pydantic import ValidationError

from src.agents.tools.calculate_isochrones import (
    CalculateIsochronesArgs,
    calculate_isochrones,
)
from src.agents.tools.compute_route import ComputeRouteArgs, compute_route
from src.agents.tools.trade_area import TradeAreaArgs
from tests.geokode_fakes import fake_platform, geokode_hit, json_response

LAT, LON = 52.6369, -1.1398


@pytest.fixture
def itinera_requests(monkeypatch, geokode_env):
    seen = []

    def get(url, params=None, **kwargs):
        seen.append(params)
        if url.endswith("/route"):
            route = {
                "geometry": [[LAT, LON], [LAT + 0.01, LON]],
                "distance_m": 1112,
                "duration_s": 800,
                "steps": [],
            }
            return json_response(route)
        corner = LON + 0.02, LAT + 0.02
        boundary = [[LAT, LON], [LAT, corner[0]], [corner[1], corner[0]]]
        return json_response({"reachable_nodes": 40, "boundary": boundary})

    monkeypatch.setenv("ITINERA_URL", "http://itinera.test")
    platform = fake_platform(
        lambda query: [geokode_hit(LAT, LON)], others=SimpleNamespace(get=get)
    )
    monkeypatch.setitem(sys.modules, "requests", platform)
    return seen


def test_driving_isochrones_use_the_car_profile(tool_outputs, itinera_requests):
    arguments = CalculateIsochronesArgs(
        place_name="Leicester",
        travel_mode="driving",
        time_minutes="10",
        output_filename="reach",
    )

    result = calculate_isochrones(**arguments.model_dump(exclude_unset=True))

    assert "Computed driving isochrones" in result
    assert [request["profile"] for request in itinera_requests] == ["car"]
    assert gpd.read_file(tool_outputs / "reach.gpkg")["mode"].tolist() == ["driving"]


def test_walking_routes_use_the_pedestrian_profile(tool_outputs, itinera_requests):
    arguments = ComputeRouteArgs(
        origin="Leicester", destination="Abbey Park", travel_mode="walking"
    )

    result = compute_route(**arguments.model_dump(exclude_unset=True))

    assert "(walking, itinera)" in result
    assert [request["profile"] for request in itinera_requests] == ["pedestrian"]


ROAD_MODES = "'driving', 'walking' or 'cycling'"
ISOCHRONE_MODES = "'driving', 'walking', 'cycling' or 'transit'"


@pytest.mark.parametrize(
    ("schema", "places", "travel_mode", "modes"),
    [
        (CalculateIsochronesArgs, {"place_name": "Leicester"}, "drive", ISOCHRONE_MODES),
        (CalculateIsochronesArgs, {"place_name": "Leicester"}, "walk", ISOCHRONE_MODES),
        *[
            (schema, places, travel_mode, ROAD_MODES)
            for schema, places in [
                (ComputeRouteArgs, {"origin": "Leicester", "destination": "Derby"}),
                (TradeAreaArgs, {"sites": "Leicester"}),
            ]
            for travel_mode in ["drive", "walk", "transit"]
        ],
    ],
)
def test_an_unknown_mode_is_refused(schema, places, travel_mode, modes):
    with pytest.raises(ValidationError, match=modes):
        schema(**places, travel_mode=travel_mode)

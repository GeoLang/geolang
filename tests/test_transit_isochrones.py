import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import geopandas as gpd
import pytest
from shapely.geometry import Point

from src.agents.tools import _transit
from src.agents.tools.calculate_isochrones import (
    CalculateIsochronesArgs,
    calculate_isochrones,
)
from src.core.tool_failures import is_tool_failure
from tests.geokode_fakes import fake_platform, geokode_hit, json_response

LAT, LON = 43.7311, 7.4197
# itinera's answer for this point on the monaco feed, leaving at 08:30 with 900 s
ISOCHRONE = json.loads(
    (Path(__file__).parent / "fixtures" / "transit_isochrone.json").read_text()
)
FEEDS = {"timezone": "Europe/Paris", "load_error": None, "feeds": [{"file": "monaco.zip"}]}


@pytest.fixture
def itinera(monkeypatch, geokode_env):
    def answer(isochrone=ISOCHRONE, feeds=FEEDS, status=200):
        requested = []

        def get(url, params=None, **kwargs):
            requested.append((url, params))
            if url == "http://itinera.test/transit/feeds":
                return json_response(feeds)
            assert url == "http://itinera.test/transit/isochrone"
            return json_response(isochrone, status)

        def post(url, **kwargs):
            raise AssertionError(f"unexpected POST {url}")

        platform = fake_platform(
            lambda query: [geokode_hit(LAT, LON)],
            others=SimpleNamespace(get=get, post=post),
        )
        monkeypatch.setitem(sys.modules, "requests", platform)
        monkeypatch.setenv("ITINERA_URL", "http://itinera.test/")
        return requested

    return answer


def transit_isochrones(**arguments):
    parsed = CalculateIsochronesArgs(
        place_name="Place d'Armes",
        travel_mode="transit",
        output_filename="reach",
        **arguments,
    )
    return calculate_isochrones(**parsed.model_dump(exclude_unset=True))


def test_each_band_is_one_row_with_every_area(tool_outputs, itinera):
    requested = itinera()

    result = transit_isochrones(time_minutes="15,30", departure="2026-12-22T08:30")

    assert requested == [
        (
            "http://itinera.test/transit/isochrone",
            {"lat": LAT, "lon": LON, "departure": "2026-12-22T08:30", "max_seconds": seconds},
        )
        for seconds in (1800, 900)
    ]
    assert "Computed transit isochrones (15, 30 min)" in result
    assert "leaving at 2026-12-22 08:30 local time" in result
    bands = gpd.read_file(tool_outputs / "reach.gpkg")
    assert bands["minutes"].tolist() == [30, 15]
    assert set(bands["mode"]) == {"transit"}
    assert bands.crs.to_epsg() == 4326
    assert len(bands.geometry[0].geoms) == len(ISOCHRONE["areas"])
    assert bands.geometry[0].is_valid
    assert bands.geometry[0].contains(Point(LON, LAT))


def test_without_a_departure_the_area_is_for_now_at_the_stops(
    tool_outputs, itinera, monkeypatch
):
    class FixedClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 22, 7, 5, tzinfo=timezone.utc).astimezone(tz)

    monkeypatch.setattr(_transit, "datetime", FixedClock)
    requested = itinera()

    transit_isochrones(time_minutes="15")

    assert requested[-1][1]["departure"] == "2026-12-22T08:05"


@pytest.mark.parametrize(
    ("answers", "arguments", "reason"),
    [
        (
            {"isochrone": {"error": "no service on 2027-02-01"}, "status": 400},
            {"departure": "2027-02-01T08:00"},
            "no service on 2027-02-01",
        ),
        (
            {"feeds": {"timezone": None, "load_error": None, "feeds": []}},
            {},
            "no public transit timetable is loaded",
        ),
    ],
)
def test_without_an_answer_no_road_area_takes_its_place(
    tool_outputs, itinera, answers, arguments, reason
):
    itinera(**answers)

    result = transit_isochrones(time_minutes="15", **arguments)

    assert is_tool_failure(result)
    assert reason in result
    assert not list(tool_outputs.glob("*.gpkg"))


def test_a_departure_is_refused_for_a_road_mode(tool_outputs, itinera):
    requested = itinera()

    result = calculate_isochrones(
        "Place d'Armes", travel_mode="walking", departure="2026-12-22T08:30"
    )

    assert is_tool_failure(result)
    assert "departure is for travel_mode transit" in result
    assert requested == []

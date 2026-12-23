import sys
from datetime import datetime, timezone
from types import SimpleNamespace

import geopandas as gpd
import pytest

from src.agents.tools import _transit
from src.agents.tools.plan_transit_trip import plan_transit_trip
from src.core.tool_failures import is_tool_failure
from tests.geokode_fakes import fake_platform, geokode_hit, json_response

FEEDS = {
    "timezone": "America/Toronto",
    "load_error": None,
    "feeds": [{"file": "ttc.zip"}],
}


def stop(name, lat, lon, **fields):
    return {"name": name, "lat": lat, "lon": lon, **fields}


def ride(departure, arrival, **fields):
    return {
        "kind": "ride",
        "departure": f"2026-12-22T{departure}:00-05:00",
        "arrival": f"2026-12-22T{arrival}:00-05:00",
        "route": {
            "short_name": "501",
            "long_name": "Queen",
            "type": 0,
            "color": "DA251D",
            "agency": "TTC",
        },
        "headsign": "Neville Park",
        "headway_s": None,
        "from": stop("Queen St at Bay St", 43.65, -79.38, pickup_type=0),
        "to": stop("Queen St at Beech Ave", 43.67, -79.3, drop_off_type=0),
        "stops_between": [stop("Queen St at Jones Ave", 43.66, -79.34)],
        "geometry": [[43.65, -79.38], [43.67, -79.3]],
        **fields,
    }


WALK = {
    "kind": "walk",
    "departure": "2026-12-22T08:31:00-05:00",
    "arrival": "2026-12-22T08:35:00-05:00",
    "distance_m": 333.4,
    "from": stop(None, 43.647, -79.38),
    "to": stop("Queen St at Bay St", 43.65, -79.38),
    "geometry": [[43.647, -79.38], [43.65, -79.38]],
    "steps": [],
}


def trip(*legs):
    return {
        "departure": legs[0]["departure"],
        "arrival": legs[-1]["arrival"],
        "duration_s": 1620,
        "rides": sum(leg["kind"] == "ride" for leg in legs),
        "walk_s": 240,
        "legs": list(legs),
    }


@pytest.fixture
def itinera(monkeypatch, geokode_env):
    def answer(feeds=FEEDS, plan=None, status=200):
        requested = []

        def get(url, params=None, **kwargs):
            requested.append((url, params))
            if url == "http://itinera.test/transit/feeds":
                return json_response(feeds)
            assert url == "http://itinera.test/transit/plan"
            return json_response(plan, status)

        def post(url, **kwargs):
            raise AssertionError(f"unexpected POST {url}")

        places = {"City Hall": (43.647, -79.38), "The Beaches": (43.67, -79.3)}
        platform = fake_platform(
            lambda query: [geokode_hit(*places[query])] if query in places else [],
            others=SimpleNamespace(get=get, post=post),
        )
        monkeypatch.setitem(sys.modules, "requests", platform)
        monkeypatch.setenv("ITINERA_URL", "http://itinera.test/")
        return requested

    return answer


def test_a_trip_is_told_leg_by_leg_and_saved_as_one_row_per_leg(tool_outputs, itinera):
    requested = itinera(plan={"journeys": [trip(WALK, ride("08:35", "08:58"))]})

    result = plan_transit_trip("City Hall", "The Beaches", "2026-12-22T08:30", "beach")

    assert requested == [
        (
            "http://itinera.test/transit/plan",
            {
                "from": "43.647,-79.38",
                "to": "43.67,-79.3",
                "departure": "2026-12-22T08:30",
            },
        )
    ]
    assert "1. 08:31 to 08:58, 27 min, 0 changes" in result
    assert "walk 333 m to Queen St at Bay St, 08:31 to 08:35" in result
    assert (
        "501 Queen from Queen St at Bay St to Queen St at Beech Ave, 08:35 to 08:58, "
        "2 stops, headsign Neville Park"
    ) in result
    assert "Timetable: TTC" in result
    assert "'Trip|outputs/beach.gpkg|#7950f2|route'" in result
    legs = gpd.read_file(tool_outputs / "beach.gpkg")
    assert legs["route"].tolist() == ["walk", "501 Queen"]
    assert list(legs.geometry[1].coords) == [(-79.38, 43.65), (-79.3, 43.67)]
    assert legs.crs.to_epsg() == 4326


def test_at_most_three_trips_are_listed_and_the_next_day_is_named(tool_outputs, itinera):
    overnight = ride("23:50", "23:59") | {"arrival": "2026-12-23T00:20:00-05:00"}
    trips = [trip(overnight)] + [trip(ride("23:55", "23:58"))] * 3
    itinera(plan={"journeys": trips})

    result = plan_transit_trip("City Hall", "The Beaches", "2026-12-22T23:45")

    assert "1. 23:50 to 00:20 on 2026-12-23" in result
    assert "\n3. " in result
    assert "\n4. " not in result


def test_an_arrival_time_lists_the_latest_departure_first(tool_outputs, itinera):
    trips = [trip(ride("08:35", "08:58")), trip(ride("07:35", "07:58"))]
    requested = itinera(plan={"journeys": trips})

    result = plan_transit_trip("City Hall", "The Beaches", arrival="2026-12-22T09:00")

    assert [params for _, params in requested] == [
        {"from": "43.647,-79.38", "to": "43.67,-79.3", "arrival": "2026-12-22T09:00"}
    ]
    assert "arriving by 2026-12-22 09:00, local time, latest departure first:" in result
    assert "earliest arrival" not in result
    assert "1. 08:35 to 08:58" in result


@pytest.fixture
def set_clock(monkeypatch):
    def install(moment):
        class FixedClock(datetime):
            @classmethod
            def now(cls, tz=None):
                return moment.astimezone(tz)

        monkeypatch.setattr(_transit, "datetime", FixedClock)

    return install


def test_a_new_zip_that_does_not_load_leaves_the_old_timetable_in_use(
    tool_outputs, itinera, set_clock
):
    set_clock(datetime(2026, 12, 22, 13, 30, tzinfo=timezone.utc))
    itinera(
        feeds=FEEDS | {"load_error": "ttc.zip: trips.txt is missing"},
        plan={"journeys": [trip(ride("08:35", "08:58"))]},
    )

    result = plan_transit_trip("City Hall", "The Beaches")

    assert not is_tool_failure(result)
    assert "1. 08:35 to 08:58" in result


def test_a_headway_and_a_phoned_pick_up_are_told(tool_outputs, itinera):
    on_demand = ride(
        "08:35",
        "08:58",
        headway_s=600,
        **{"from": stop("Depot", 43.65, -79.38, pickup_type=2)},
    )
    itinera(plan={"journeys": [trip(on_demand)]})

    result = plan_transit_trip("City Hall", "The Beaches", "2026-12-22T08:30")

    assert "about every 10 min, phone the agency to be picked up" in result


def test_without_a_departure_the_trip_leaves_now_in_the_time_zone_of_the_stops(
    tool_outputs, itinera, set_clock
):
    set_clock(datetime(2026, 12, 22, 3, 5, tzinfo=timezone.utc))
    requested = itinera(plan={"journeys": [trip(ride("22:10", "22:30"))]})

    result = plan_transit_trip("City Hall", "The Beaches")

    assert requested[-1][1]["departure"] == "2026-12-21T22:05"
    assert "leaving at 2026-12-21 22:05 or later" in result


@pytest.mark.parametrize(
    ("answers", "departure", "reason"),
    [
        (
            {"plan": {"error": "no service on 2027-02-01"}, "status": 400},
            "2027-02-01T08:00",
            "no service on 2027-02-01",
        ),
        (
            {"feeds": {"timezone": None, "load_error": None, "feeds": []}},
            None,
            "no public transit timetable is loaded",
        ),
        (
            {"feeds": {"timezone": None, "load_error": "trips.txt is missing", "feeds": []}},
            None,
            "trips.txt is missing",
        ),
    ],
)
def test_a_trip_that_cannot_be_planned_says_why(
    tool_outputs, itinera, answers, departure, reason
):
    itinera(**answers)

    result = plan_transit_trip("City Hall", "The Beaches", departure)

    assert is_tool_failure(result)
    assert reason in result
    assert not list(tool_outputs.glob("*.gpkg"))


def test_without_itinera_there_is_no_other_source(tool_outputs, itinera, monkeypatch):
    itinera()
    monkeypatch.delenv("ITINERA_URL")

    result = plan_transit_trip("City Hall", "The Beaches", "2026-12-22T08:30")

    assert is_tool_failure(result)
    assert "ITINERA_URL is not set" in result


def test_an_unknown_place_is_named(tool_outputs, itinera):
    itinera()

    assert "'Atlantis'" in plan_transit_trip("City Hall", "Atlantis", "2026-12-22T08:30")

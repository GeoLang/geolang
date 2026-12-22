import os
import re
from datetime import datetime
from typing import Optional
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field

from src.core.place_lookup import geocode_point, place_not_found
from src.core.utils import tool_output_path

ITINERA_TIMEOUT_SECONDS = 30
MOST_TRIPS_LISTED = 3
TRIP_COLOR = "#7950f2"
PICKUP_NOTES = {2: "phone the agency to be picked up", 3: "arrange the pick-up with the driver"}
DROP_OFF_NOTES = {2: "phone the agency to be dropped off", 3: "tell the driver where to stop"}


class PlanTransitTripArgs(BaseModel):
    origin: str
    destination: str
    departure: Optional[str] = Field(
        None, description="Local time, e.g. 2026-12-22T08:30. Default now."
    )
    arrival: Optional[str] = Field(None, description="Arrive by, in place of departure.")
    output_filename: Optional[str] = None


class TransitUnavailable(Exception):
    pass


def transit_answer(path: str, params: dict | None = None) -> dict:
    import requests

    base_url = os.environ.get("ITINERA_URL", "").rstrip("/")
    if not base_url:
        raise TransitUnavailable("ITINERA_URL is not set, so there are no timetables.")
    try:
        response = requests.get(
            f"{base_url}/transit/{path}", params=params, timeout=ITINERA_TIMEOUT_SECONDS
        )
    # requests' own exceptions subclass OSError
    except OSError as error:
        raise TransitUnavailable(f"itinera is unreachable: {error}") from error
    if response.ok:
        return response.json()
    try:
        reason = response.json()["error"]
    except (ValueError, KeyError):
        reason = f"itinera answered HTTP {response.status_code}"
    raise TransitUnavailable(reason)


def time_now_at_the_stops() -> str:
    feeds = transit_answer("feeds")
    # itinera keeps the feeds loaded before when a new zip does not load
    if not feeds["feeds"]:
        if feeds["load_error"]:
            raise TransitUnavailable(f"the timetables did not load: {feeds['load_error']}")
        raise TransitUnavailable("no public transit timetable is loaded.")
    return datetime.now(ZoneInfo(feeds["timezone"])).strftime("%Y-%m-%dT%H:%M")


def clock(time: str, asked_date: str) -> str:
    date, hours_and_minutes = time[:10], time[11:16]
    return hours_and_minutes if date == asked_date else f"{hours_and_minutes} on {date}"


def route_name(leg: dict) -> str:
    if leg["kind"] == "walk":
        return "walk"
    names = (leg["route"]["short_name"], leg["route"]["long_name"])
    return " ".join(name for name in names if name)


def describe_leg(leg: dict, asked_date: str) -> str:
    times = f"{clock(leg['departure'], asked_date)} to {clock(leg['arrival'], asked_date)}"
    if leg["kind"] == "walk":
        end = leg["to"]["name"] or "the destination"
        return f"walk {round(leg['distance_m'])} m to {end}, {times}"
    stop_count = len(leg["stops_between"]) + 1
    parts = [
        f"{route_name(leg)} from {leg['from']['name']} to {leg['to']['name']}",
        times,
        f"{stop_count} stop{'' if stop_count == 1 else 's'}",
        f"headsign {leg['headsign']}" if leg["headsign"] else None,
        f"about every {round(leg['headway_s'] / 60)} min" if leg["headway_s"] else None,
        PICKUP_NOTES.get(leg["from"]["pickup_type"]),
        DROP_OFF_NOTES.get(leg["to"]["drop_off_type"]),
    ]
    return ", ".join(part for part in parts if part)


def describe_trip(number: int, trip: dict, asked_date: str) -> str:
    rides = trip["rides"]
    changes = "on foot" if rides == 0 else f"{rides - 1} change{'' if rides == 2 else 's'}"
    heading = (
        f"{number}. {clock(trip['departure'], asked_date)} to "
        f"{clock(trip['arrival'], asked_date)}, {round(trip['duration_s'] / 60)} min, {changes}"
    )
    return "\n".join([heading, *(f"   - {describe_leg(leg, asked_date)}" for leg in trip["legs"])])


def save_legs(trip: dict, filename: str) -> None:
    import geopandas as gpd
    from shapely.geometry import LineString

    rows = [
        {
            "leg": number,
            "kind": leg["kind"],
            "route": route_name(leg),
            "from_stop": leg["from"]["name"],
            "to_stop": leg["to"]["name"],
            "departure": leg["departure"],
            "arrival": leg["arrival"],
            "geometry": LineString([(lon, lat) for lat, lon in leg["geometry"]]),
        }
        for number, leg in enumerate(trip["legs"], start=1)
    ]
    layer = gpd.GeoDataFrame(rows, geometry="geometry", crs="EPSG:4326")
    layer.to_file(tool_output_path("output_filename", filename), driver="GPKG")


def plan_transit_trip(
    origin: str,
    destination: str,
    departure: str | None = None,
    output_filename: str | None = None,
    arrival: str | None = None,
) -> str:
    """Plan a trip by bus, tram, subway, train or ferry from the timetable."""
    places = {name: geocode_point(name) for name in (origin, destination)}
    for name, point in places.items():
        if point is None:
            return place_not_found(name)

    try:
        if not departure and not arrival:
            departure = time_now_at_the_stops()
        times = {"departure": departure, "arrival": arrival}
        trips = transit_answer(
            "plan",
            {
                "from": "{},{}".format(*places[origin]),
                "to": "{},{}".format(*places[destination]),
                **{name: time for name, time in times.items() if time},
            },
        )["journeys"]
    except TransitUnavailable as error:
        return f"ERROR: no public transit trip: {error}"

    default_stem = re.sub(r"[^\w]+", "_", f"transit_{origin[:12]}_to_{destination[:12]}")
    stem = (output_filename or default_stem).removesuffix(".gpkg")
    save_legs(trips[0], f"{stem}.gpkg")

    if arrival:
        asked = f"arriving by {arrival.replace('T', ' ')}"
        order = "latest departure first"
        asked_date = arrival[:10]
    else:
        asked = f"leaving at {departure.replace('T', ' ')} or later"
        order = "earliest arrival first"
        asked_date = departure[:10]
    listed = [
        describe_trip(number, trip, asked_date)
        for number, trip in enumerate(trips[:MOST_TRIPS_LISTED], start=1)
    ]
    agencies = sorted(
        {
            leg["route"]["agency"]
            for trip in trips[:MOST_TRIPS_LISTED]
            for leg in trip["legs"]
            if leg["kind"] == "ride"
        }
    )
    latitudes, longitudes = zip(*places.values())
    return "\n".join(
        [
            f"Trips from {origin} to {destination} {asked}, local time, {order}:",
            *listed,
            *([f"Timetable: {', '.join(agencies)}"] if agencies else []),
            f"Saved the legs of trip 1 to outputs/{stem}.gpkg. Show it with the emit_ui_spec "
            f"layer entry 'Trip|outputs/{stem}.gpkg|{TRIP_COLOR}|route'. "
            f"Center: lon={sum(longitudes) / len(longitudes):.4f}, "
            f"lat={sum(latitudes) / len(latitudes):.4f}",
        ]
    )


TOOL_FUNCTION = plan_transit_trip
TOOL_SCHEMA = PlanTransitTripArgs

import json
import re
from typing import Optional

from pydantic import BaseModel, Field

from src.core.layer_files import replace_geopackage
from src.core.place_lookup import geocode_point, place_not_found
from src.core.utils import tool_output_path

from ._transit import TransitUnavailable, time_now_at_the_stops, transit_answer

MOST_TRIPS_LISTED = 3
MOST_ALERTS_LISTED = 3
LONGEST_ALERT_CHARACTERS = 300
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
    wheelchair: bool = Field(False, description="Step-free only.")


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
        f"{times} (live)" if leg["live"] else times,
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


def in_english_or_first(translations: list[dict]) -> str:
    # gtfs-realtime languages are bcp 47 codes, en or en-CA
    english = [
        translation
        for translation in translations
        if (translation["language"] or "").lower().split("-")[0] == "en"
    ]
    return next((translation["text"] for translation in english or translations), "")


def quoted_alert(alert: dict) -> str | None:
    texts = [
        " ".join(in_english_or_first(alert[part]).split()) for part in ("header", "description")
    ]
    text = ": ".join(dict.fromkeys(filter(None, texts)))
    if not text:
        return None
    if len(text) > LONGEST_ALERT_CHARACTERS:
        text = f"{text[:LONGEST_ALERT_CHARACTERS]}..."
    return json.dumps(text, ensure_ascii=False)


def list_alerts(heading: str, lines: list[str]) -> list[str]:
    if not lines:
        return []
    left_out = len(lines) - MOST_ALERTS_LISTED
    return [
        f"{heading}, quoted from the agency:",
        *(f"   - {line}" for line in lines[:MOST_ALERTS_LISTED]),
        *([f"   - {left_out} more not listed"] if left_out > 0 else []),
    ]


def agency_alerts(alerts: list[dict]) -> list[str]:
    quotes = dict.fromkeys(filter(None, map(quoted_alert, alerts)))
    return list_alerts("Alerts for a whole agency", list(quotes))


def ride_alerts(trips: list[dict]) -> list[str]:
    rides_of_alert: dict[str, list[str]] = {}
    for number, trip in enumerate(trips, start=1):
        for leg in trip["legs"]:
            if leg["kind"] == "walk":
                continue
            for quote in filter(None, map(quoted_alert, leg["alerts"])):
                rides_of_alert.setdefault(quote, []).append(f"trip {number} {route_name(leg)}")
    return list_alerts(
        "Alerts for single rides",
        [f"{', '.join(dict.fromkeys(rides))}: {quote}" for quote, rides in rides_of_alert.items()],
    )


def describe_left_out(left_out: dict) -> str:
    return (
        "Only step-free trips. Slope, kerbs, surface and width are not checked. Left out of all "
        f"timetables because their accessibility is unknown: {left_out['trips_without_information']} trips, "
        f"{left_out['stops_without_information']} stops, "
        f"{left_out['entrances_without_information']} station entrances. Accessible stops "
        "with no listed step-free way: "
        f"{left_out['accessible_stops_without_step_free_way']}."
    )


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
    replace_geopackage(layer, tool_output_path("output_filename", filename))


def plan_transit_trip(
    origin: str,
    destination: str,
    departure: str | None = None,
    output_filename: str | None = None,
    arrival: str | None = None,
    wheelchair: bool = False,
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
        answer = transit_answer(
            "plan",
            {
                "from": "{},{}".format(*places[origin]),
                "to": "{},{}".format(*places[destination]),
                **{name: time for name, time in times.items() if time},
                **({"wheelchair": "true"} if wheelchair else {}),
            },
        )
    except TransitUnavailable as error:
        return "\n".join(
            [f"ERROR: no public transit trip: {error}", *agency_alerts(error.alerts)]
        )
    trips = answer["journeys"]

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
    listed_trips = trips[:MOST_TRIPS_LISTED]
    agencies = sorted(
        {
            leg["route"]["agency"]
            for trip in listed_trips
            for leg in trip["legs"]
            if leg["kind"] == "ride"
        }
    )
    latitudes, longitudes = zip(*places.values())
    return "\n".join(
        [
            *agency_alerts(answer["alerts"]),
            f"Trips from {origin} to {destination} {asked}, local time, {order}:",
            *(
                describe_trip(number, trip, asked_date)
                for number, trip in enumerate(listed_trips, start=1)
            ),
            *ride_alerts(listed_trips),
            *([describe_left_out(answer["left_out_for_wheelchair"])] if wheelchair else []),
            *([f"Timetable: {', '.join(agencies)}"] if agencies else []),
            f"Saved the legs of trip 1 to outputs/{stem}.gpkg. Show it with the emit_ui_spec "
            f"layer entry 'Trip|outputs/{stem}.gpkg|{TRIP_COLOR}|route'. "
            f"Center: lon={sum(longitudes) / len(longitudes):.4f}, "
            f"lat={sum(latitudes) / len(latitudes):.4f}",
        ]
    )


TOOL_FUNCTION = plan_transit_trip
TOOL_SCHEMA = PlanTransitTripArgs

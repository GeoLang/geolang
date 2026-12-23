import os
from datetime import datetime
from zoneinfo import ZoneInfo

ITINERA_TIMEOUT_SECONDS = 30


class TransitUnavailable(Exception):
    def __init__(self, reason: str, *, alerts: list[dict] | None = None):
        super().__init__(reason)
        self.alerts = alerts or []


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
        body = response.json()
        reason = body["error"]
    except (ValueError, KeyError) as error:
        raise TransitUnavailable(f"itinera answered HTTP {response.status_code}") from error
    # itinera sends alerts with a 404 only
    raise TransitUnavailable(reason, alerts=body.get("alerts"))


def time_now_at_the_stops() -> str:
    feeds = transit_answer("feeds")
    # itinera keeps the feeds loaded before when a new zip does not load
    if not feeds["feeds"]:
        if feeds["load_error"]:
            raise TransitUnavailable(f"the timetables did not load: {feeds['load_error']}")
        raise TransitUnavailable("no public transit timetable is loaded.")
    return datetime.now(ZoneInfo(feeds["timezone"])).strftime("%Y-%m-%dT%H:%M")


def transit_polygons(lat: float, lon: float, times: list[int], departure: str) -> list[dict]:
    from shapely.geometry import MultiPolygon

    features = []
    for minutes in sorted(times, reverse=True):
        answer = transit_answer(
            "isochrone",
            {"lat": lat, "lon": lon, "departure": departure, "max_seconds": minutes * 60},
        )
        if not answer["areas"]:
            continue
        polygons = [
            [[(point_lon, point_lat) for point_lat, point_lon in ring] for ring in rings]
            for rings in answer["areas"]
        ]
        features.append(
            {
                "geometry": MultiPolygon([(outer, holes) for outer, *holes in polygons]),
                "minutes": minutes,
                "mode": "transit",
                "road_detail": "itinera",
                "departure": departure,
            }
        )
    return features

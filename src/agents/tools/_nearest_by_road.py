import os

from ._isochrones import ITINERA_PROFILES

# itinera refuses more points in one list, and more pairs in one request
ITINERA_MAXIMUM_POINTS = 100
ITINERA_MAXIMUM_PAIRS = 2_500
MAXIMUM_ORIGINS = 1_000
ITINERA_TIMEOUT_SECONDS = 60


def _coordinates(layer) -> list[dict]:
    points = layer.to_crs(layer.estimate_utm_crs()).geometry.centroid.to_crs("EPSG:4326")
    return [{"lat": point.y, "lon": point.x} for point in points]


def nearest_by_road(origins, targets, travel_mode: str):
    import pandas as pd
    import requests

    base_url = os.environ.get("ITINERA_URL", "").rstrip("/")
    if not base_url:
        raise ValueError("ITINERA_URL is not set, so there are no roads to travel on.")
    if len(targets) > ITINERA_MAXIMUM_POINTS or len(origins) > MAXIMUM_ORIGINS:
        raise ValueError(
            f"by road there can be {MAXIMUM_ORIGINS} origins and {ITINERA_MAXIMUM_POINTS} "
            f"targets, not {len(origins)} and {len(targets)}. Clip the layers to a smaller area."
        )
    demand_points, facilities = _coordinates(origins), _coordinates(targets)
    points_per_request = min(ITINERA_MAXIMUM_POINTS, ITINERA_MAXIMUM_PAIRS // len(facilities))
    matches = []
    for first in range(0, len(demand_points), points_per_request):
        response = requests.post(
            f"{base_url}/network/closest-facility",
            json={
                "demand_points": demand_points[first : first + points_per_request],
                "facilities": facilities,
                "profile": ITINERA_PROFILES[travel_mode],
            },
            timeout=ITINERA_TIMEOUT_SECONDS,
        )
        if not response.ok:
            raise ValueError(f"itinera found no nearest target: {response.json()['error']}")
        matches += [
            {
                "origin_row": first + match["demand_index"],
                "target_row": match["facility_index"],
                "travel_minutes": round(match["duration_s"] / 60, 1),
            }
            for match in response.json()["assignments"]
        ]
    return pd.DataFrame(matches, columns=["origin_row", "target_row", "travel_minutes"])

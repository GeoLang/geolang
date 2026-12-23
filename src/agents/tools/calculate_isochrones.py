from pydantic import BaseModel, Field
from typing import Literal, Optional
from src.core.layer_files import replace_geopackage
from src.core.place_lookup import geocode_point, place_not_found
from src.core.utils import tool_output_path

from ._isochrones import isochrone_polygons
from ._transit import TransitUnavailable, time_now_at_the_stops, transit_polygons


class CalculateIsochronesArgs(BaseModel):
    place_name: str = Field(
        ...,
        description="Place or address, e.g. 'Canary Wharf, London'.",
    )
    travel_mode: Literal["driving", "walking", "cycling", "transit"] = "walking"
    departure: Optional[str] = Field(
        None,
        description="With transit, local time e.g. 2026-12-22T08:30. Default now.",
    )
    time_minutes: str = Field(
        "5,10,15",
        description="Minutes, e.g. '5,10,15'.",
    )
    road_detail: str = Field(
        "auto",
        description=(
            "Roads to download: 'full' for walking, cycling or drives up to 15 min, "
            "'major' for drives of 15 to 60 min, 'motorway' for over 60 min, 'auto' decides."
        ),
    )
    output_filename: Optional[str] = Field(
        None,
        description="Output name, no extension.",
    )


def calculate_isochrones(
    place_name: str,
    travel_mode: str = "walking",
    time_minutes: str = "5,10,15",
    road_detail: str = "auto",
    output_filename: str = None,
    departure: str | None = None,
) -> str:
    """
    Walk, cycle, drive or public transit time isochrones around a place,
    one polygon per time.
    """

    import geopandas as gpd

    # Parse times
    times = sorted(set(int(t.strip()) for t in time_minutes.split(",")))
    if not times:
        return "No valid time values provided."
    if max(times) > 60 and travel_mode.lower() == "walking":
        return "Walking isochrones over 60 minutes cover too large an area. Use driving or reduce the time."

    driving = travel_mode.lower() == "driving"
    by_transit = travel_mode == "transit"
    if departure and not by_transit:
        return f"ERROR: departure is for travel_mode transit, not {travel_mode}."

    location = geocode_point(place_name)
    if location is None:
        return place_not_found(place_name)
    lat, lon = location

    if not output_filename:
        safe_place = (
            place_name.lower().replace(" ", "_").replace(",", "")[:18].strip("_")
        )
        output_filename = f"{safe_place}_{travel_mode[:4]}_isochrones"

    # Strip .gpkg if already present to avoid double extension
    if output_filename.lower().endswith(".gpkg"):
        output_filename = output_filename[:-5]
    output_path = tool_output_path("output_filename", f"{output_filename}.gpkg")

    if by_transit:
        try:
            departure = departure or time_now_at_the_stops()
            features = transit_polygons(lat, lon, times, departure)
        except TransitUnavailable as error:
            return f"ERROR: no public transit area: {error}"
    else:
        features = isochrone_polygons(lat, lon, travel_mode, times, road_detail)
    if isinstance(features, str):
        return features
    drawn_times = {feature["minutes"] for feature in features}
    missing_times = [str(t) for t in times if t not in drawn_times]
    if missing_times:
        raise ValueError(
            f"no {travel_mode} area came back for {', '.join(missing_times)} minutes "
            f"around {place_name}, so nothing was saved. Too few roads are reached in "
            "that time, ask for longer ones."
        )

    for feature in features:
        feature["place"] = place_name

    gdf = gpd.GeoDataFrame(features, crs="EPSG:4326")
    replace_geopackage(gdf, output_path)

    time_str = ", ".join(str(t) for t in sorted(times))
    saved = (
        f"{len(gdf)} zones saved to outputs/{output_filename}.gpkg. "
        f"Center: lon={lon:.4f}, lat={lat:.4f}"
    )
    if by_transit:
        return (
            f"Computed transit isochrones ({time_str} min) around {place_name} leaving at "
            f"{departure.replace('T', ' ')} local time, using the timetables in itinera. {saved}"
        )
    detail = features[0]["road_detail"]
    if detail == "itinera":
        return (
            f"Computed {travel_mode} isochrones ({time_str} min) around {place_name} "
            f"using itinera. {saved}"
        )
    if driving:
        return (
            f"Computed driving isochrones ({time_str} min) around {place_name} "
            f"using Valhalla routing. {saved}"
        )
    return (
        f"Computed {travel_mode} isochrones ({time_str} min) around {place_name} "
        f"using road_detail='{detail}'. {saved}"
    )


TOOL_FUNCTION = calculate_isochrones
TOOL_SCHEMA = CalculateIsochronesArgs
TOOL_SUPERSEDED_BY = ("analysis.travel_time",)

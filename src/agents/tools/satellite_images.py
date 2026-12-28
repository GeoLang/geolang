import math
from typing import Literal, Optional

from pydantic import BaseModel, Field

from src.core.place_lookup import GeocoderUnavailable, geocode_point, place_not_found

from .raster_op import RasterOpFailed, error_answer, result_of, tiletopia_answer

KILOMETRES_PER_DEGREE = 111.32


class SatelliteImagesArgs(BaseModel):
    measure: str = Field(
        ...,
        description=(
            "ndvi vegetation, evi dense vegetation, ndwi open water, nbr burned land, ndmi "
            "moisture, ndbi built-up, ground_temperature, vv radar for floods, vh radar for "
            "forest, or a band: blue green red nir swir1 swir2"
        ),
    )
    period: list[str] = Field(
        ..., min_length=2, max_length=2, description="First and last day, YYYY-MM-DD"
    )
    compare_with: Optional[list[str]] = Field(
        None,
        min_length=2,
        max_length=2,
        description="An earlier period, subtracted from period. For a yearly change, the same months",
    )
    result: Literal["period", "trend", "unusual", "filled", "season"] = Field(
        "period",
        description=(
            "trend: significant change per year. unusual: period against the same days of "
            "earlier years. filled: one cloud free day. season: start, peak and end of growth, "
            "with a whole year as period"
        ),
    )
    first_year: Optional[int] = Field(
        None, description="For trend and unusual. The same days of each year since then are used"
    )
    day: Optional[str] = Field(
        None, description="For filled, inside period, whose other images fill the clouds"
    )
    statistic: Literal["median", "mean", "lowest", "highest", "latest", "count"] = "median"
    place: Optional[str] = Field(None, description="Place name. Give place or region")
    size_km: float = Field(10, gt=0, le=40, description="Side of the square around place")
    region: Optional[list[float]] = Field(
        None, min_length=4, max_length=4, description="West, south, east, north in degrees"
    )
    least_change: Optional[float] = Field(
        None,
        description="With compare_with, answers the areas that changed by this. nbr has 0.27",
    )
    collection: Optional[str] = Field(
        None, description="sentinel-2, 10 m since 2017, landsat, 30 m since 1982, or sentinel-1 radar"
    )
    cell_size: Optional[float] = Field(None, description="Metres")
    most_cloud_percent: Optional[float] = Field(None, description="60 when left out")


def _square_around(place: str, size_km: float) -> list[float]:
    try:
        point = geocode_point(place)
    except GeocoderUnavailable as error:
        raise RasterOpFailed(f"{error} Give region instead of place.") from error
    if point is None:
        raise RasterOpFailed(place_not_found(place))
    latitude, longitude = point
    north_south = size_km / 2 / KILOMETRES_PER_DEGREE
    east_west = north_south / math.cos(math.radians(latitude))
    return [
        longitude - east_west,
        latitude - north_south,
        longitude + east_west,
        latitude + north_south,
    ]


def _first_collection_with(measure: str) -> str:
    choices = tiletopia_answer("GET", "/image-periods")
    collections = choices["collections"]
    if not collections:
        raise RasterOpFailed("this server has no satellite images set up.")
    for collection in collections:
        if measure in collection["measures"]:
            return collection["id"]
    measures = ", ".join(choice["kind"] for choice in choices["measures"])
    raise RasterOpFailed(f"there is no measure {measure}. The measures are {measures}.")


# tiletopia searches the image archive for up to 30 seconds before it answers
SEARCH_TIMEOUT_SECONDS = 45


def satellite_images(
    measure: str,
    period: list[str],
    compare_with: list[str] = None,
    result: str = "period",
    first_year: int = None,
    day: str = None,
    statistic: str = "median",
    place: str = None,
    size_km: float = 10,
    region: list[float] = None,
    least_change: float = None,
    collection: str = None,
    cell_size: float = None,
    most_cloud_percent: float = None,
) -> str:
    """
    Map vegetation, water, burned land, moisture, built-up land or ground temperature from
    the clear satellite images of a period, its change since an earlier one, or its trend over
    years: how much burned, where a wetland dries out, where was built, how bad a drought is. Shows the result and answers with
    its numbers and the images used. raster_op can read the result.
    """
    if (place is None) == (region is None):
        return "ERROR: give either place or region."
    options = {
        "first_year": first_year,
        "day": day,
        "compare_with": compare_with,
        "least_change": least_change,
        "cell_size": cell_size,
        "most_cloud_percent": most_cloud_percent,
    }
    try:
        body = {
            "collection": collection or _first_collection_with(measure),
            "measure": measure,
            "result": result,
            "statistic": statistic,
            "period": period,
            "region": region or _square_around(place, size_km),
            **{name: value for name, value in options.items() if value is not None},
        }
        started = tiletopia_answer("POST", "/image-periods", body, SEARCH_TIMEOUT_SECONDS)
        # tiletopia makes the name from its own titles and the days, no user text is in it
        return result_of(started, "the image run", started["name"], {"measure": measure})
    except RasterOpFailed as error:
        return error_answer(error)


TOOL_FUNCTION = satellite_images
TOOL_SCHEMA = SatelliteImagesArgs

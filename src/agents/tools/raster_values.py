import json
import re
from typing import Literal, Optional

import httpx
from pydantic import BaseModel, Field

from src.core.layer_files import (
    read_layer_file,
    unused_column_names,
    write_derived_layer,
)
from src.core.user_token import service_headers
from src.core.utils import tool_input_path, tool_output_path

from ._tiletopia import tiletopia_url

PLATFORM_TERRAIN = "terrain"
Statistic = Literal[
    "count",
    "mean",
    "minimum",
    "maximum",
    "sum",
    "standard_deviation",
    "median",
    "most_common",
]
DEFAULT_STATISTICS = ["mean", "minimum", "maximum"]


class RasterValuesArgs(BaseModel):
    rasters: list[str] = Field(
        ...,
        min_length=1,
        max_length=10,
        description="Asset ids from list_tilesets, or terrain for the platform's heights.",
    )
    layer_path: Optional[str] = Field(
        None,
        description="Filename of a layer of points or polygons.",
    )
    longitude: Optional[float] = Field(
        None, description="Of one place, instead of layer_path."
    )
    latitude: Optional[float] = None
    statistics: Optional[list[Statistic]] = Field(
        None, description="For polygons. most_common is for classes such as land cover."
    )
    output_filename: Optional[str] = None


class RasterValuesFailed(Exception):
    pass


# tiletopia ends a request after 50 seconds, and downloads heights for up to 30 before that
REQUEST_TIMEOUT_SECONDS = 90
PAYLOAD_TOO_LARGE = 413


class TooManyPlaces(RasterValuesFailed):
    pass


def _tiletopia_answer(method: str, route: str, body: dict | None = None) -> dict:
    try:
        response = httpx.request(
            method,
            f"{tiletopia_url()}/api/v1/{route}",
            json=body,
            headers=service_headers(),
            timeout=REQUEST_TIMEOUT_SECONDS,
        )
    except httpx.HTTPError as error:
        raise RasterValuesFailed(f"tiletopia was not reached: {error}") from error
    if response.is_success:
        return response.json()
    if response.headers.get("content-type") != "application/json":
        raise RasterValuesFailed(f"tiletopia answered {response.status_code}")
    failure = TooManyPlaces if response.status_code == PAYLOAD_TOO_LARGE else RasterValuesFailed
    raise failure(response.json()["error"])


def _raster_input(raster: str) -> str | dict:
    return PLATFORM_TERRAIN if raster == PLATFORM_TERRAIN else {"asset": raster}


def _raster_name(raster: str) -> str:
    if raster == PLATFORM_TERRAIN:
        return PLATFORM_TERRAIN
    try:
        name = _tiletopia_answer("GET", f"assets/{raster}")["name"]
    except RasterValuesFailed as error:
        raise RasterValuesFailed(f"there is no asset {raster} of this user") from error
    # viewer markers in a tool's answer start with two underscores, and a file name can contain them
    words = re.sub(r"[\W_]+", "_", re.sub(r"\.\w{2,4}$", "", name)).strip("_")
    return words[:40] or "raster"


# tiletopia's limits of one request
MOST_POINTS = 10_000
MOST_POLYGONS = 1_000


def _values_in_parts(route: str, raster: str, places: list, key: str, extra: dict) -> dict:
    most_places = MOST_POINTS if key == "points" else MOST_POLYGONS
    if len(places) > most_places:
        parts = [places[i : i + most_places] for i in range(0, len(places), most_places)]
    else:
        body = {"raster": _raster_input(raster), key: places, **extra}
        try:
            return _tiletopia_answer("POST", route, body)
        except TooManyPlaces:
            if len(places) == 1:
                raise
            middle = len(places) // 2
            parts = [places[:middle], places[middle:]]
    answers = [_values_in_parts(route, raster, part, key, extra) for part in parts]
    result_key = "values" if key == "points" else "polygons"
    return {
        "bands": answers[0]["bands"],
        result_key: [row for answer in answers for row in answer[result_key]],
    }


def _columns_at_points(raster: str, points: list) -> dict[str, list]:
    answer = _values_in_parts("raster-values", raster, points, "points", {})
    return {
        _band_suffix(answer["bands"], band): [
            None if row is None else row[index] for row in answer["values"]
        ]
        for index, band in enumerate(answer["bands"])
    }


def _columns_of_polygons(raster: str, polygons: list, statistics: list[str]) -> dict[str, list]:
    extra = {"statistics": statistics}
    answer = _values_in_parts("raster-statistics", raster, polygons, "polygons", extra)
    return {
        f"{_band_suffix(answer['bands'], band)}_{statistic}": [
            row[index][statistic] for row in answer["polygons"]
        ]
        for index, band in enumerate(answer["bands"])
        for statistic in statistics
    }


def _band_suffix(bands: list[int], band: int) -> str:
    return f"_b{band}" if len(bands) > 1 else ""


def _values_at_place(rasters: list[str], place: list[float]) -> str:
    values = {}
    for raster in rasters:
        answer = _tiletopia_answer(
            "POST", "raster-values", {"raster": _raster_input(raster), "points": [place]}
        )
        [of_bands] = answer["values"]
        values[raster] = (
            "outside the raster"
            if of_bands is None
            else {f"band {band}": value for band, value in zip(answer["bands"], of_bands)}
        )
    return json.dumps(
        {
            "longitude": place[0],
            "latitude": place[1],
            "values": values,
            "note": "null means the raster has no value there. terrain is in metres.",
        }
    )


def _layer_with_values(
    rasters: list[str], layer_path: str, statistics: list[str], output_filename: str | None
) -> str:
    import shapely

    layer = read_layer_file(tool_input_path("layer_path", layer_path))
    layer = layer.set_crs("EPSG:4326") if layer.crs is None else layer.to_crs("EPSG:4326")
    layer = layer[~(layer.geometry.isna() | layer.geometry.is_empty)].reset_index(drop=True)
    shapes = layer.geometry
    if len(layer) and shapes.geom_type.isin(["Point"]).all():
        places = [[point.x, point.y] for point in shapes]
        columns_of = _columns_at_points
        extra = ()
    elif len(layer) and shapes.geom_type.isin(["Polygon", "MultiPolygon"]).all():
        places = [json.loads(shape) for shape in shapely.to_geojson(shapely.force_2d(shapes))]
        columns_of = _columns_of_polygons
        extra = (statistics,)
    else:
        raise RasterValuesFailed("the layer has to be all points or all polygons")

    added = []
    for raster in rasters:
        name = _raster_name(raster)
        found = columns_of(raster, places, *extra)
        names = unused_column_names([f"{name}{suffix}" for suffix in found], layer.columns)
        for column, values in zip(names, found.values()):
            layer[column] = values
            layer[column] = layer[column].astype("float64")
        added.extend(names)

    if not output_filename:
        stem = re.sub(r"\.\w+$", "", layer_path.split("/")[-1])[:30]
        output_filename = f"{stem}_raster_values"
    output_filename = output_filename.removesuffix(".gpkg")
    output_path = tool_output_path("output_filename", f"{output_filename}.gpkg")
    write_derived_layer(layer, output_path, [layer])

    ranges = []
    for column in added:
        present = layer[column].dropna()
        ranges.append(
            f"{column}: {len(present)} of {len(layer)} features have a value"
            + (
                f", from {present.min():.6g} to {present.max():.6g}, mean {present.mean():.6g}"
                if len(present)
                else ""
            )
        )
    return (
        f"Added {len(added)} columns to the {len(layer)} features of the layer. "
        + ". ".join(ranges)
        + ". A feature without a value is outside the raster, on cells without data, or a "
        "polygon too small to contain the centre of a cell. "
        f"Saved to outputs/{output_filename}.gpkg."
    )


def raster_values(
    rasters: list[str],
    layer_path: str = None,
    longitude: float = None,
    latitude: float = None,
    statistics: list[str] = None,
    output_filename: str = None,
) -> str:
    """
    Values of the user's rasters or the platform's terrain at one place, or added as columns
    to a layer: the value at each point, or statistics per polygon (zonal statistics).
    """
    has_place = longitude is not None and latitude is not None
    if has_place == bool(layer_path):
        return "ERROR: pass either layer_path, or longitude and latitude."
    try:
        if has_place:
            return _values_at_place(rasters, [longitude, latitude])
        return _layer_with_values(
            rasters, layer_path, statistics or DEFAULT_STATISTICS, output_filename
        )
    except RasterValuesFailed as error:
        # tiletopia's error texts can include a file name, and viewer markers start with two underscores
        return "ERROR: " + re.sub("_{2,}", "_", str(error))


TOOL_FUNCTION = raster_values
TOOL_SCHEMA = RasterValuesArgs

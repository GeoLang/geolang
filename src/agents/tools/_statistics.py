from src.core.user_token import service_headers

from ._geodukt import error_detail, geodukt_url

UNSHADED_COLOR = "#9ca3af"
SIGNIFICANCE_LEVEL = 0.05


class StatisticsRefused(Exception):
    pass


def require_columns(layer, names: list[str]) -> None:
    columns = [name for name in layer.columns if name != layer.geometry.name]
    for name in names:
        if name not in columns:
            raise StatisticsRefused(
                f"the layer has no column {name}. It has: {', '.join(columns)}"
            )


def number_columns(layer) -> list[str]:
    from pandas.api.types import is_bool_dtype, is_numeric_dtype

    return [
        name
        for name in layer.columns
        if name != layer.geometry.name
        and is_numeric_dtype(layer[name])
        and not is_bool_dtype(layer[name])
    ]


def number_column(layer, name: str) -> dict:
    import numpy as np

    require_columns(layer, [name])
    choices = number_columns(layer)
    if name not in choices:
        raise StatisticsRefused(
            f"{name} is not a number column. The number columns are: {', '.join(choices)}"
        )
    values = layer[name].to_numpy(dtype=float, na_value=np.nan).tolist()
    return {
        "name": name,
        "numbers": [value if np.isfinite(value) else None for value in values],
    }


def in_longitude_latitude(layer):
    if layer.crs is None:
        return layer.set_crs("EPSG:4326")
    return layer.to_crs("EPSG:4326")


def feature_locations(layer) -> dict:
    import numpy as np
    import shapely

    centroids = shapely.centroid(layer.geometry.to_numpy())
    longitudes, latitudes = shapely.get_x(centroids), shapely.get_y(centroids)
    return {
        "distance": "great_circle",
        "coordinates": [
            [longitude, latitude] if np.isfinite(longitude) else None
            for longitude, latitude in zip(longitudes.tolist(), latitudes.tolist())
        ],
    }


def run_statistics(request: dict) -> dict:
    import requests

    url = geodukt_url()
    try:
        response = requests.post(
            f"{url}/statistics",
            json=request,
            headers=service_headers(),
            # geodukt queues a request for up to 60 seconds, and the longest run takes two minutes
            timeout=(10, 240),
        )
    except requests.RequestException as error:
        raise StatisticsRefused(f"geodukt is unreachable at {url}: {error}") from error
    if response.status_code != 200:
        raise StatisticsRefused(
            f"geodukt could not compute this: {error_detail(response)}"
        )
    return response.json()


def describe_left_out(report: dict) -> str:
    if not report["left_out_count"]:
        return ""
    return f" {report['left_out_count']} features with no value or no geometry were left out."

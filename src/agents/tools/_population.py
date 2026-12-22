import os

from src.core.geodesic import geodesic_area_km2
from src.core.layer_files import open_raster_file, read_layer_file
from src.core.utils import census_areas_path, population_raster_path

GHSL_SOURCE = "GHSL GHS-POP 2020 (zonal sum)"
WORLDPOP_SOURCE = "WorldPop wpgpas 2020 (age-sex pyramid sum)"
NO_SOURCE = "unavailable"

WORLDPOP_STATS_URL = "https://api.worldpop.org/v1/services/stats"
WORLDPOP_TASK_URL = "https://api.worldpop.org/v1/tasks"
WORLDPOP_DATASET = "wpgpas"
WORLDPOP_YEAR = 2020
WORLDPOP_POLL_SECONDS = 30
WORLDPOP_POLL_INTERVAL_SECONDS = 1.5


# census area outlines leave slivers between them and along the shore
LARGEST_IGNORED_SHARE = 0.01


def population_inside(polygon, raster_path: str | None = None) -> tuple[int | None, str]:
    if raster_path:
        return _gridded_population(polygon, raster_path)
    areas = _census_areas_touching(polygon)
    if areas is None:
        return _gridded_population(polygon, population_raster_path())

    census_total = _area_weighted_population(polygon, areas)
    census_source = areas["source"].iloc[0]
    outside = polygon.difference(areas.union_all())
    outside_share = geodesic_area_km2(outside) / geodesic_area_km2(polygon)
    if outside_share <= LARGEST_IGNORED_SHARE:
        return round(census_total), census_source
    outside_total, outside_source = _gridded_population(
        outside, population_raster_path()
    )
    if outside_total is None:
        return None, NO_SOURCE
    return (
        round(census_total) + outside_total,
        f"{census_source}, and {outside_source} for the {outside_share:.0%} of the "
        "area outside it",
    )


def _census_areas_touching(polygon):
    path = census_areas_path()
    if not os.path.exists(path):
        return None
    areas = read_layer_file(path, bbox=polygon.bounds)
    # a census leaves the count empty where it is withheld for privacy
    areas = areas[areas["population"].notna()]
    areas = areas[areas.intersects(polygon)]
    return None if areas.empty else areas


def _area_weighted_population(polygon, areas) -> float:
    return sum(
        population * geodesic_area_km2(area.intersection(polygon)) / geodesic_area_km2(area)
        for population, area in zip(areas["population"], areas.geometry)
    )


def _gridded_population(polygon, raster_path: str | None) -> tuple[int | None, str]:
    raster_total = ghsl_sum(polygon, raster_path)
    if raster_total is not None:
        return int(round(raster_total)), GHSL_SOURCE
    worldpop_total = worldpop_polygon(polygon)
    if worldpop_total is not None:
        return int(round(worldpop_total)), WORLDPOP_SOURCE
    return None, NO_SOURCE


def ghsl_sum(polygon, raster_path: str | None) -> float | None:
    if not raster_path:
        return None
    import geopandas as gpd
    import numpy as np
    from rasterio.mask import mask as rio_mask
    from shapely.geometry import box, mapping

    with open_raster_file(raster_path) as src:
        geom = gpd.GeoSeries([polygon], crs="EPSG:4326").to_crs(src.crs).iloc[0]
        if not box(*src.bounds).covers(geom):
            return None
        nodata = src.nodata if src.nodata is not None else -9999
        out_image, _ = rio_mask(src, [mapping(geom)], crop=True, nodata=nodata)
        data = out_image[0].astype(float)
        data[data == nodata] = np.nan
        data[data < 0] = np.nan
        return float(np.nansum(data))


def worldpop_polygon(polygon) -> float | None:
    import json
    import time

    import requests

    geojson = json.dumps(
        {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "properties": {},
                    "geometry": polygon.__geo_interface__,
                }
            ],
        }
    )
    try:
        resp = requests.get(
            WORLDPOP_STATS_URL,
            params={
                "dataset": WORLDPOP_DATASET,
                "year": WORLDPOP_YEAR,
                "geojson": geojson,
            },
            timeout=30,
        )
        if resp.status_code != 200:
            return None
        taskid = resp.json().get("taskid")
        if not taskid:
            return None
        deadline = time.time() + WORLDPOP_POLL_SECONDS
        while True:
            task = requests.get(f"{WORLDPOP_TASK_URL}/{taskid}", timeout=30)
            tj = task.json() if task.status_code == 200 else {}
            if tj.get("status") == "finished":
                # wpgpas reports people per age class and sex, never a total
                pyramid = (tj.get("data") or {}).get("agesexpyramid") or []
                if not pyramid:
                    return None
                return sum(
                    float(c.get("male") or 0) + float(c.get("female") or 0)
                    for c in pyramid
                )
            if tj.get("status") in ("failed", "error"):
                return None
            if time.time() >= deadline:
                return None
            time.sleep(WORLDPOP_POLL_INTERVAL_SECONDS)
    except Exception:
        pass
    return None

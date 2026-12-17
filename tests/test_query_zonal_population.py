import sys

import geopandas as gpd
import numpy as np
import pandas as pd
import pyproj
import pytest
import rasterio
from rasterio.transform import from_origin

from src.agents.tools.query_zonal_population import query_zonal_population
from src.core.errors import PathRefused
from tests.test_tools import (
    LAT,
    LON,
    PYRAMID_TOTAL,
    _cells_inside,
    _circle,
    _fake_worldpop,
    _write_pop_raster,
)


def write_isochrones(outputs, radii_by_minutes):
    rings = pd.concat([_circle(radius) for radius in radii_by_minutes.values()])
    rings["minutes"] = list(radii_by_minutes)
    rings.to_file(outputs / "isochrones.gpkg", driver="GPKG")
    return rings


def test_nested_isochrones_count_shared_ground_once(tool_outputs, tmp_path):
    rings = write_isochrones(tool_outputs, {5: 1000, 10: 2500, 15: 4000})
    transform = _write_pop_raster(tmp_path / "ghsl_pop.tif")

    result = query_zonal_population("isochrones.gpkg", "Leicester", output_filename="zones")

    inside_each = [_cells_inside(transform, ring) for ring in rings.geometry]
    zones = gpd.read_file(tool_outputs / "zones.gpkg").set_index("minutes")
    assert zones["population"].tolist() == pytest.approx(inside_each, rel=0.01)
    assert f"total {zones.loc[15, 'population']:,} people" in result, result


def test_a_mollweide_raster_is_read_where_the_polygon_is(tool_outputs, tmp_path):
    write_isochrones(tool_outputs, {30: 10_000})
    to_mollweide = pyproj.Transformer.from_crs("EPSG:4326", "ESRI:54009", always_xy=True)
    center_x, center_y = to_mollweide.transform(LON, LAT)
    size = 40
    left, top = center_x - size * 500, center_y + size * 500
    people = np.arange(size * size, dtype="float64").reshape(size, size)
    with rasterio.open(
        tmp_path / "ghsl_pop.tif",
        "w",
        driver="GTiff",
        height=size,
        width=size,
        count=1,
        dtype="float64",
        crs="ESRI:54009",
        transform=from_origin(left, top, 1000, 1000),
        nodata=-200.0,
    ) as raster:
        raster.write(people, 1)

    query_zonal_population("isochrones.gpkg", "Leicester", output_filename="zones")

    columns, rows = np.meshgrid(np.arange(size), np.arange(size))
    longitudes, latitudes = to_mollweide.transform(
        left + 1000 * (columns + 0.5), top - 1000 * (rows + 0.5), direction="INVERSE"
    )
    _, _, distances = pyproj.Geod(ellps="WGS84").inv(
        np.full(people.shape, LON), np.full(people.shape, LAT), longitudes, latitudes
    )
    expected = people[distances <= 10_000].sum()
    population = gpd.read_file(tool_outputs / "zones.gpkg")["population"].iloc[0]
    assert population == pytest.approx(expected, rel=0.02)


def test_without_a_raster_worldpop_is_asked_once_for_the_total(monkeypatch, tool_outputs):
    write_isochrones(tool_outputs, {5: 1000, 10: 2500})
    submits = []
    monkeypatch.setitem(sys.modules, "requests", _fake_worldpop(submits=submits))

    result = query_zonal_population("isochrones.gpkg", "Leicester", output_filename="zones")

    assert len(submits) == 1
    assert f"total {PYRAMID_TOTAL:,} people" in result, result
    assert "No breakdown by zone" in result
    assert "population" not in gpd.read_file(tool_outputs / "zones.gpkg").columns


def test_a_named_raster_that_is_missing_is_not_swapped_for_the_default(tool_outputs, tmp_path):
    write_isochrones(tool_outputs, {5: 1000})
    _write_pop_raster(tmp_path / "ghsl_pop.tif")

    with pytest.raises(PathRefused, match="no file named 'survey_2025.tif'"):
        query_zonal_population(
            "isochrones.gpkg", "Leicester", ghsl_raster_path="survey_2025.tif"
        )

import geopandas as gpd
import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin
from shapely.geometry import box

from src.agents.tools import _population
from src.agents.tools._population import GHSL_SOURCE, population_inside

CENSUS = "Test Census 2021"
PEOPLE_PER_CELL = 5
CELL_DEGREES = 0.001


@pytest.fixture
def population_directory(tool_outputs, tmp_path, monkeypatch):
    monkeypatch.setattr(_population, "worldpop_polygon", lambda polygon: None)
    directory = tmp_path / "population"
    directory.mkdir()
    return directory


def write_census(directory, populations_by_box):
    gpd.GeoDataFrame(
        {"population": list(populations_by_box.values()), "source": CENSUS},
        geometry=[box(*bounds) for bounds in populations_by_box],
        crs="EPSG:4326",
    ).to_file(directory / "census.gpkg", driver="GPKG")


def write_grid(directory):
    with rasterio.open(
        directory / "ghsl_pop.tif",
        "w",
        driver="GTiff",
        height=100,
        width=100,
        count=1,
        dtype="float64",
        crs="EPSG:4326",
        transform=from_origin(0, 0.1, CELL_DEGREES, CELL_DEGREES),
        nodata=-200.0,
    ) as raster:
        raster.write(np.full((100, 100), float(PEOPLE_PER_CELL)), 1)


def test_a_census_area_counts_by_the_share_of_it_inside(population_directory):
    write_census(
        population_directory, {(0, 0, 0.02, 0.02): 1000, (0.02, 0, 0.04, 0.02): 400}
    )
    write_grid(population_directory)

    people, source = population_inside(box(0.01, 0, 0.04, 0.02))

    assert people == pytest.approx(500 + 400, abs=1)
    assert source == CENSUS


def test_the_grid_counts_what_the_census_leaves_out(population_directory):
    write_census(population_directory, {(0, 0, 0.02, 0.02): 1000})
    write_grid(population_directory)

    people, source = population_inside(box(0.01, 0, 0.05, 0.02))

    cells_outside = 30 * 20
    assert people == pytest.approx(500 + cells_outside * PEOPLE_PER_CELL, abs=1)
    assert CENSUS in source and GHSL_SOURCE in source and "75%" in source


def test_an_area_with_a_withheld_count_comes_from_the_grid(population_directory):
    write_census(
        population_directory, {(0, 0, 0.02, 0.02): 1000, (0.02, 0, 0.04, 0.02): None}
    )
    write_grid(population_directory)

    people, _ = population_inside(box(0, 0, 0.04, 0.02))

    assert people == pytest.approx(1000 + 20 * 20 * PEOPLE_PER_CELL, abs=1)


def test_no_count_is_given_when_nothing_covers_the_part_outside(population_directory):
    write_census(population_directory, {(0, 0, 0.02, 0.02): 1000})

    assert population_inside(box(0, 0, 0.04, 0.02))[0] is None


def test_away_from_the_census_the_grid_is_the_only_source(population_directory):
    write_census(population_directory, {(0.08, 0.08, 0.09, 0.09): 1000})
    write_grid(population_directory)

    people, source = population_inside(box(0, 0, 0.02, 0.02))

    assert people == 20 * 20 * PEOPLE_PER_CELL
    assert source == GHSL_SOURCE


def test_a_raster_named_by_the_caller_is_used_instead(population_directory):
    write_census(population_directory, {(0, 0, 0.02, 0.02): 1000})
    write_grid(population_directory)

    people, source = population_inside(
        box(0, 0, 0.02, 0.02), str(population_directory / "ghsl_pop.tif")
    )

    assert people == 20 * 20 * PEOPLE_PER_CELL
    assert source == GHSL_SOURCE

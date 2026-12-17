import sys
from types import SimpleNamespace

import geopandas as gpd
import numpy as np
import pyproj
import pytest
import rasterio
from rasterio.transform import from_origin
from shapely.geometry import Point, box

from src.agents.tools.service_gap import service_gap

UTM_30N = "EPSG:32630"
# south-west corner of the study areas, well inside the UTM zone
LEFT, BOTTOM = 640_000, 5_708_000


def write_layer(outputs, name, geometries, crs=UTM_30N):
    gpd.GeoDataFrame(geometry=geometries, crs=crs).to_file(outputs / name, driver="GPKG")


def write_raster(path, people, left, top):
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        height=people.shape[0],
        width=people.shape[1],
        count=1,
        dtype="float64",
        crs=UTM_30N,
        transform=from_origin(left, top, 1000, 1000),
        nodata=-200.0,
    ) as raster:
        raster.write(people, 1)


def cell_at(cells, x, y):
    return cells[cells.contains(Point(x, y))].iloc[0]


def test_facilities_are_searched_for_around_the_whole_study_area(monkeypatch, tool_outputs):
    width, height = 40_000, 20_000
    middle = BOTTOM + height / 2 + 100
    write_layer(tool_outputs, "city.gpkg", [box(LEFT, BOTTOM, LEFT + width, BOTTOM + height)])
    hospitals = gpd.GeoSeries(
        [
            Point(LEFT + width / 2 + 100, middle),
            Point(LEFT + width - 1_900, middle),
            # outside the city, in reach of its edge
            Point(LEFT - 1_500, middle),
        ],
        crs=UTM_30N,
    ).to_crs("EPSG:4326")
    frame = gpd.GeoDataFrame({"amenity": "hospital"}, geometry=hospitals, index=range(3))

    monkeypatch.setitem(
        sys.modules,
        "osmnx",
        SimpleNamespace(
            features_from_polygon=lambda polygon, tags: frame[frame.intersects(polygon)]
        ),
    )

    result = service_gap(
        "London",
        "hospitals",
        service_radius_km=1.0,
        boundary_path="city.gpkg",
        grid_resolution_m=1000,
        output_filename="gaps",
    )

    assert "3 facilities found" in result, result
    cells = gpd.read_file(tool_outputs / "gaps.gpkg").to_crs(UTM_30N)
    assert cell_at(cells, LEFT + width - 1_900, middle)["gap_class"] == "SERVED"
    assert cell_at(cells, LEFT + 500, middle)["gap_class"] == "UNDERSERVED"

    ten_km_away = cell_at(cells, LEFT + width / 2 - 9_500, middle)
    assert ten_km_away["gap_class"] == "GAP"
    assert ten_km_away["min_dist_m"] == pytest.approx(9_600, abs=150)
    # nothing was searched for past 4 km from this corner, so a nearer one is possible
    corner = cell_at(cells, LEFT + 500, BOTTOM + height - 500)
    assert corner["gap_class"] == "GAP"
    assert np.isnan(corner["min_dist_m"])


def test_a_facility_type_found_nowhere_near_is_said_so(monkeypatch, tool_outputs):
    from osmnx._errors import InsufficientResponseError

    def no_match(polygon, tags):
        raise InsufficientResponseError("No matching features. Check query location, tags, and log.")

    monkeypatch.setitem(sys.modules, "osmnx", SimpleNamespace(features_from_polygon=no_match))

    result = service_gap("51.5, -0.12", "hospitals", service_radius_km=2.0)

    assert "No 'hospitals' features found in the study area or within 6km of it" in result


@pytest.mark.parametrize("grid_resolution_m", [250, 500, 1000])
def test_people_in_gaps_add_up_to_the_people_in_the_raster(
    tool_outputs, tmp_path, grid_resolution_m
):
    write_layer(tool_outputs, "district.gpkg", [box(LEFT, BOTTOM, LEFT + 4_000, BOTTOM + 4_000)])
    write_layer(tool_outputs, "clinic.gpkg", [Point(LEFT + 60_000, BOTTOM)])
    people = np.arange(100, dtype="float64").reshape(10, 10)
    write_raster(tmp_path / "ghsl_pop.tif", people, LEFT - 3_000, BOTTOM + 7_000)

    service_gap(
        "district",
        "clinic.gpkg",
        boundary_path="district.gpkg",
        grid_resolution_m=grid_resolution_m,
        population_weight=True,
        output_filename="gaps",
    )

    # the district is raster rows 3 to 6 and columns 3 to 6
    cells = gpd.read_file(tool_outputs / "gaps.gpkg").to_crs(UTM_30N)
    assert cells["population"].sum() == pytest.approx(people[3:7, 3:7].sum(), rel=0.01)
    south_west = cells[cells.centroid.within(box(LEFT, BOTTOM, LEFT + 1_000, BOTTOM + 1_000))]
    assert south_west["population"].sum() == pytest.approx(people[6, 3], rel=0.01)


def test_cells_outside_the_raster_have_no_population(tool_outputs, tmp_path):
    write_layer(tool_outputs, "district.gpkg", [box(LEFT, BOTTOM, LEFT + 4_000, BOTTOM + 4_000)])
    write_layer(tool_outputs, "clinic.gpkg", [Point(LEFT + 60_000, BOTTOM)])
    # covers the first column of cells and half of the second
    write_raster(tmp_path / "ghsl_pop.tif", np.full((8, 8), 1000.0), LEFT - 6_500, BOTTOM + 6_000)

    result = service_gap(
        "district",
        "clinic.gpkg",
        boundary_path="district.gpkg",
        grid_resolution_m=1000,
        population_weight=True,
        output_filename="gaps",
    )

    cells = gpd.read_file(tool_outputs / "gaps.gpkg").to_crs(UTM_30N)
    east = cells[cells.centroid.x > LEFT + 2_000]
    assert len(east) == 8
    assert east["population"].isna().all()
    assert cells["population"].sum() == pytest.approx(6_000, rel=0.01)
    assert "8 cells are outside the population raster" in result, result


def test_population_weighting_without_a_raster_is_refused(tool_outputs):
    write_layer(tool_outputs, "clinic.gpkg", [Point(LEFT, BOTTOM)])

    result = service_gap(
        "51.5, -0.12", "clinic.gpkg", population_weight=True, output_filename="gaps"
    )

    assert "needs a GHS-POP raster" in result, result
    assert not (tool_outputs / "gaps.gpkg").exists()


def test_the_default_study_area_is_ten_kilometres_on_the_ground(tool_outputs):
    write_layer(tool_outputs, "clinic.gpkg", [Point(LEFT, BOTTOM)])

    service_gap("51.5, -0.12", "clinic.gpkg", output_filename="gaps")

    west, south, east, north = gpd.read_file(tool_outputs / "gaps.gpkg").total_bounds
    ellipsoid = pyproj.Geod(ellps="WGS84")
    assert ellipsoid.inv(west, 51.5, east, 51.5)[2] == pytest.approx(20_000, abs=700)
    assert ellipsoid.inv(-0.12, south, -0.12, north)[2] == pytest.approx(20_000, abs=700)

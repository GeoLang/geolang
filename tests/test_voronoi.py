import geopandas as gpd
import pytest
from shapely.geometry import Point, box

from src.agents.tools.voronoi import voronoi

CITY = box(-0.15, 51.45, -0.05, 51.55)


def write_layers(outputs, hospitals):
    gpd.GeoDataFrame(
        {"name": list(hospitals)}, geometry=list(hospitals.values()), crs="EPSG:4326"
    ).to_file(outputs / "hospitals.gpkg", driver="GPKG")
    gpd.GeoDataFrame(geometry=[CITY], crs="EPSG:4326").to_file(outputs / "city.gpkg", driver="GPKG")


def test_a_point_whose_cell_misses_the_boundary_gets_no_cell(tool_outputs):
    write_layers(
        tool_outputs,
        {
            "north": Point(-0.10, 51.53),
            "south": Point(-0.10, 51.47),
            "east": Point(-0.06, 51.50),
            "far east": Point(0.90, 51.50),
            "far west": Point(-1.10, 51.50),
        },
    )

    result = voronoi("hospitals.gpkg", boundary_path="city.gpkg", output_filename="cells")

    assert "3 cells from 5 input points" in result, result
    assert "2 points are left out" in result
    cells = gpd.read_file(tool_outputs / "cells.gpkg")
    assert sorted(cells["name"]) == ["east", "north", "south"]
    # cells that overlap add up to more than the city
    assert cells.geometry.area.sum() == pytest.approx(CITY.area, rel=1e-3)


def test_a_city_with_every_point_outside_is_still_covered(tool_outputs):
    # 33 km east, three times the height of the city
    write_layers(
        tool_outputs,
        {
            "a": Point(0.37, 51.49),
            "b": Point(0.37, 51.51),
            "c": Point(0.39, 51.49),
            "d": Point(0.39, 51.51),
        },
    )

    voronoi("hospitals.gpkg", boundary_path="city.gpkg", output_filename="cells")

    cells = gpd.read_file(tool_outputs / "cells.gpkg")
    assert sorted(cells["name"]) == ["a", "b"]
    assert cells.geometry.area.sum() == pytest.approx(CITY.area, rel=1e-3)


def write_numbered_hospitals(outputs):
    gpd.GeoDataFrame(
        {"code": ["n", "s", "e"], "name": ["north", "south", "east"]},
        geometry=[Point(-0.10, 51.53), Point(-0.10, 51.47), Point(-0.06, 51.50)],
        crs="EPSG:4326",
    ).to_file(outputs / "hospitals.gpkg", driver="GPKG")


def test_a_label_does_not_replace_the_name_column(tool_outputs):
    write_numbered_hospitals(tool_outputs)

    result = voronoi("hospitals.gpkg", label_col="code", output_filename="cells")

    assert "Labelled by 'code', in the column 'name_2'" in result
    cells = gpd.read_file(tool_outputs / "cells.gpkg")
    assert cells["name"].tolist() == ["north", "south", "east"]
    assert cells["code"].tolist() == cells["name_2"].tolist() == ["n", "s", "e"]


def test_a_label_column_the_points_do_not_have_is_refused(tool_outputs):
    write_numbered_hospitals(tool_outputs)

    result = voronoi("hospitals.gpkg", label_col="beds", output_filename="cells")

    assert "no column 'beds'" in result
    assert "code, name" in result
    assert not (tool_outputs / "cells.gpkg").exists()

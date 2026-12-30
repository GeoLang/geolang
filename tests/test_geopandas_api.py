import pathlib

import geopandas as gpd
import pytest

from src.agents.tools.geopandas_api import geopandas_api
from src.core import utils


@pytest.fixture
def outputs(tmp_path, monkeypatch):
    # the tree dirs are read once at import, so the env var alone misses them
    monkeypatch.setenv("TOOL_EXEC_DIR", str(tmp_path))
    monkeypatch.setattr(utils, "EXEC_DIR", str(tmp_path))
    monkeypatch.setattr(utils, "OUTPUTS_ROOT", str(tmp_path / "outputs"))
    monkeypatch.setattr(utils, "USER_DATA_ROOT", tmp_path / "user_data")
    return pathlib.Path(utils.caller_outputs_dir())


@pytest.mark.parametrize("function_name", ["buffer", "to_file"])
def test_a_geodataframe_method_is_refused_by_name(outputs, function_name):
    """A method of a GeoDataFrame is not a function of the geopandas module."""
    with pytest.raises(ValueError, match=f"'{function_name}' is not supported"):
        geopandas_api(function_name=function_name)


SWITZERLAND_POPULATION = 8574832


@pytest.fixture
def countries(outputs):
    from shapely.geometry import Point

    gpd.GeoDataFrame(
        {
            "NAME": ["Switzerland", "Austria"],
            "POP_EST": [SWITZERLAND_POPULATION, 8877067],
            "CONTINENT": ["Europe", "Europe"],
        },
        geometry=[Point(8.2, 46.8), Point(14.1, 47.6)],
        crs="EPSG:4326",
    ).to_file(outputs / "europe_countries.gpkg", driver="GPKG")
    return "europe_countries.gpkg"


def test_read_file_returns_the_rows_of_the_columns_asked_for(countries):
    result = geopandas_api(
        function_name="read_file", dataset_path=countries, columns="NAME, POP_EST"
    )

    assert f"Switzerland,{SWITZERLAND_POPULATION}" in result
    assert "Columns: NAME, POP_EST, CONTINENT" in result


def test_read_file_without_columns_reads_no_values(countries):
    result = geopandas_api(function_name="read_file", dataset_path=countries)

    assert "Columns: NAME, POP_EST, CONTINENT" in result
    assert "Switzerland" not in result


def test_read_file_names_a_column_the_file_lacks(countries):
    with pytest.raises(ValueError, match="no column POPULATION"):
        geopandas_api(
            function_name="read_file", dataset_path=countries, columns="NAME,POPULATION"
        )


def test_the_logged_arguments_are_only_the_ones_given(countries):
    result = geopandas_api(
        function_name="read_file", dataset_path=countries, columns="NAME"
    )

    arguments = next(line for line in result.splitlines() if line.startswith("Arguments:"))
    assert "module" not in arguments
    assert "'columns': 'NAME'" in arguments


def test_touching_polygons_get_different_color_ids(outputs):
    from shapely.geometry import Polygon, box

    triangle = Polygon([(0, 0), (2, 3), (4, 0)])
    centre = (2, 1)
    # each piece touches the other two, the island touches nothing
    pieces = [
        Polygon([start, end, centre])
        for start, end in zip(triangle.exterior.coords, triangle.exterior.coords[1:])
    ]
    gpd.GeoDataFrame(
        {"name": ["left", "right", "bottom", "island", "no shape"]},
        geometry=[*pieces, box(8, 8, 9, 9), None],
        crs="EPSG:4326",
    ).to_file(outputs / "parishes.gpkg", driver="GPKG")

    result = geopandas_api(
        function_name="color_neighbours",
        dataset_path="parishes.gpkg",
        output_path="colored.gpkg",
    )

    assert "5 polygons in 3 colours" in result
    colored = gpd.read_file(outputs / "colored.gpkg").set_index("name")["color_id"]
    assert set(colored[["left", "right", "bottom"]]) == {"1", "2", "3"}
    assert colored["island"] in {"1", "2", "3"}


def test_coloring_neighbours_refuses_a_layer_of_points(countries):
    with pytest.raises(ValueError, match="needs a layer of polygons"):
        geopandas_api(function_name="color_neighbours", dataset_path=countries)

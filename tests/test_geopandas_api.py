import pathlib

import geopandas as gpd
import pytest

from src.agents.tools.geopandas_api import ALLOWED_FUNCTIONS, geopandas_api
from src.core import utils

# handled by a branch in the tool rather than by a geopandas attribute
LOCAL_FUNCTIONS = {"filter", "proximity_analysis"}


@pytest.fixture
def outputs(tmp_path, monkeypatch):
    # the tree dirs are read once at import, so the env var alone misses them
    monkeypatch.setenv("TOOL_EXEC_DIR", str(tmp_path))
    monkeypatch.setattr(utils, "EXEC_DIR", str(tmp_path))
    monkeypatch.setattr(utils, "OUTPUTS_ROOT", str(tmp_path / "outputs"))
    monkeypatch.setattr(utils, "USER_DATA_ROOT", tmp_path / "user_data")
    return pathlib.Path(utils.caller_outputs_dir())


@pytest.mark.parametrize("function_name", sorted(ALLOWED_FUNCTIONS))
def test_every_advertised_function_is_one_the_tool_can_run(function_name):
    assert function_name in LOCAL_FUNCTIONS or hasattr(gpd, function_name)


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

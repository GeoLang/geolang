import geopandas as gpd
import pytest
from pydantic import ValidationError
from shapely.geometry import Point, box

from src.agents.tools.aggregate_by_region import AggregateByRegionArgs, aggregate_by_region


@pytest.fixture
def counties_and_towns(tool_outputs):
    counties = gpd.GeoDataFrame(
        {"name": ["Washington", "Washington", "Lincoln"], "state": ["OR", "OH", "OR"]},
        geometry=[box(0, 0, 1, 1), box(2, 0, 3, 1), box(4, 0, 5, 1)],
        crs="EPSG:4326",
    )
    towns = gpd.GeoDataFrame(
        {"name": ["a", "b", "c"], "population": [10, 200, 4000]},
        geometry=[Point(0.5, 0.5), Point(2.4, 0.5), Point(2.6, 0.5)],
        crs="EPSG:4326",
    )
    counties.to_file(tool_outputs / "counties.gpkg", driver="GPKG")
    towns.to_file(tool_outputs / "towns.gpkg", driver="GPKG")
    return tool_outputs


@pytest.mark.parametrize(
    ("agg_func", "oregon", "ohio"), [("sum", 10, 4200), ("mean", 10, 2100), ("max", 10, 4000)]
)
def test_regions_with_one_name_keep_their_own_figures(counties_and_towns, agg_func, oregon, ohio):
    result = aggregate_by_region(
        "counties.gpkg",
        "towns.gpkg",
        agg_columns="population",
        agg_func=agg_func,
        region_label_col="name",
        output_filename="totals",
    )

    assert "3 total features matched" in result, result
    rows = gpd.read_file(counties_and_towns / "totals.gpkg")
    assert len(rows) == 3
    figures = rows[rows["name"] == "Washington"].set_index("state")
    assert figures.loc["OR", "population"] == oregon
    assert figures.loc["OH", "population"] == ohio
    assert figures["feature_count"].to_dict() == {"OR": 1, "OH": 2}


def test_counting_keeps_regions_with_one_name_apart(counties_and_towns):
    aggregate_by_region("counties.gpkg", "towns.gpkg", output_filename="counts")

    rows = gpd.read_file(counties_and_towns / "counts.gpkg")
    washingtons = rows[rows["name"] == "Washington"].set_index("state")
    assert washingtons["feature_count"].to_dict() == {"OR": 1, "OH": 2}


@pytest.mark.parametrize("agg_func", ["average", "median"])
def test_a_function_the_tool_does_not_have_is_refused(agg_func):
    with pytest.raises(ValidationError, match="agg_func"):
        AggregateByRegionArgs(
            regions_path="counties.gpkg", features_path="towns.gpkg", agg_func=agg_func
        )


def test_a_label_column_the_regions_do_not_have_is_refused(counties_and_towns):
    result = aggregate_by_region("counties.gpkg", "towns.gpkg", region_label_col="county")

    assert "no column 'county'" in result
    assert "name, state" in result


def test_a_second_run_on_its_own_output_reports_the_columns_it_wrote(counties_and_towns):
    aggregate_by_region(
        "counties.gpkg", "towns.gpkg", agg_columns="population", output_filename="totals"
    )

    result = aggregate_by_region(
        "totals.gpkg",
        "towns.gpkg",
        agg_columns="population, income",
        agg_func="max",
        output_filename="totals",
    )

    assert "2/3 regions have data, 3 total features matched" in result
    assert "'population_2' (max of population)" in result
    assert "Not in the features layer: income" in result
    assert "feature count in 'feature_count_2'" in result
    assert "Top regions: Washington (2), Washington (1)." in result
    rows = gpd.read_file(counties_and_towns / "totals.gpkg").set_index("state")
    ohio = rows.loc["OH"]
    assert [ohio["population"], ohio["population_2"]] == [4200, 4000]
    assert [ohio["feature_count"], ohio["feature_count_2"]] == [2, 2]


def test_a_feature_count_column_can_be_aggregated(counties_and_towns):
    aggregate_by_region("counties.gpkg", "towns.gpkg", output_filename="counts")

    result = aggregate_by_region(
        "counties.gpkg", "counts.gpkg", agg_columns="feature_count", output_filename="totals"
    )

    assert "'feature_count' (sum of feature_count)" in result
    rows = gpd.read_file(counties_and_towns / "totals.gpkg")
    assert rows["feature_count"].max() == 2
    assert rows["feature_count_2"].max() == 1

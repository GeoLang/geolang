import geopandas as gpd
import pytest
from shapely.geometry import Point, box

from src.agents.tools.spatial_join import spatial_join


@pytest.mark.parametrize(("how", "rows"), [("inner", 5), ("left", 6)])
def test_a_feature_in_two_polygons_is_one_feature(tool_outputs, how, rows):
    gpd.GeoDataFrame(
        {"name": ["centre", "near centre", "edge", "outside"]},
        geometry=[Point(0, 0), Point(0.5, 0.5), Point(1.5, 0), Point(5, 5)],
        crs="EPSG:4326",
    ).to_file(tool_outputs / "shops.gpkg", driver="GPKG")
    gpd.GeoDataFrame(
        {"minutes": [5, 10]},
        geometry=[box(-1, -1, 1, 1), box(-2, -2, 2, 2)],
        crs="EPSG:4326",
    ).to_file(tool_outputs / "rings.gpkg", driver="GPKG")

    result = spatial_join("shops.gpkg", "rings.gpkg", how=how, output_filename="joined")

    assert "3 of 4 features fall within" in result
    assert f"The layer has {rows} rows" in result
    assert len(gpd.read_file(tool_outputs / "joined.gpkg")) == rows


def test_the_reply_names_the_columns_the_file_has(tool_outputs):
    gpd.GeoDataFrame(
        {"name": ["shop"]}, geometry=[Point(0, 0)], crs="EPSG:4326"
    ).to_file(tool_outputs / "shops.gpkg", driver="GPKG")
    gpd.GeoDataFrame(
        {"Name": ["district"], "index_score": [7]},
        geometry=[box(-1, -1, 1, 1)],
        crs="EPSG:4326",
    ).to_file(tool_outputs / "districts.gpkg", driver="GPKG")

    first = spatial_join("shops.gpkg", "districts.gpkg", output_filename="joined")
    second = spatial_join("joined.gpkg", "districts.gpkg", output_filename="joined")

    assert "Polygon attributes added: Name_2, index_score." in first
    assert "Polygon attributes added: Name_3, index_score_2." in second
    [row] = gpd.read_file(tool_outputs / "joined.gpkg").drop(columns="geometry").to_dict("records")
    assert row == {
        "name": "shop",
        "Name_2": "district",
        "index_score": 7,
        "Name_3": "district",
        "index_score_2": 7,
    }

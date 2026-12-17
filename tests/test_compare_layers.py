import geopandas as gpd
import pytest
from shapely.geometry import box

from src.agents.tools.compare_layers import compare_layers


def test_two_small_lots_that_overlap_are_not_reported_as_apart(tool_outputs):
    # 60 by 50 metres each, the second 30 metres east of the first
    for name, west in (("before", 626_000), ("after", 626_030)):
        gpd.GeoDataFrame(
            geometry=[box(west, 5_833_000, west + 60, 5_833_050)], crs="EPSG:32630"
        ).to_file(tool_outputs / f"{name}.gpkg", driver="GPKG")

    result = compare_layers("before.gpkg", "after.gpkg", output_filename="lots")

    assert "(33.3% of union)" in result
    assert "Jaccard similarity:   0.333" in result
    assert "0 km²" not in result
    overlap = gpd.read_file(tool_outputs / "lots_intersection.gpkg")
    assert overlap["area_km2"].iloc[0] == pytest.approx(0.0015, rel=0.01)

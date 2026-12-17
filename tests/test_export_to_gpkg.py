import geopandas as gpd
from shapely.geometry import Point

from src.agents.tools.export_to_gpkg import export_to_gpkg
from src.core.layer_files import read_layer_file


def layer(year):
    return gpd.GeoDataFrame({"year": [year]}, geometry=[Point(1.0, 2.0)], crs="EPSG:4326")


def test_an_export_replaces_the_file_that_has_its_name(tool_outputs):
    layer(2023).to_file(tool_outputs / "parcels.gpkg", driver="GPKG")
    layer(2024).to_file(tool_outputs / "update.gpkg", driver="GPKG")

    result = export_to_gpkg("update.gpkg", "parcels.gpkg", layer_name="latest")

    assert "Exported to GPKG successfully" in result, result
    assert read_layer_file(tool_outputs / "parcels.gpkg")["year"].tolist() == [2024]
    assert gpd.list_layers(tool_outputs / "parcels.gpkg")["name"].tolist() == ["latest"]


def test_a_tool_writing_over_an_export_replaces_it(tool_outputs):
    layer(2023).to_file(tool_outputs / "source.gpkg", driver="GPKG")
    export_to_gpkg("source.gpkg", "parcels.gpkg")

    layer(2024).to_file(tool_outputs / "parcels.gpkg", driver="GPKG")

    assert read_layer_file(tool_outputs / "parcels.gpkg")["year"].tolist() == [2024]


def test_a_layer_can_be_exported_onto_itself(tool_outputs):
    layer(2023).to_file(tool_outputs / "parcels.gpkg", driver="GPKG")

    result = export_to_gpkg("parcels.gpkg", "parcels.gpkg")

    assert "Features: 1" in result, result
    assert read_layer_file(tool_outputs / "parcels.gpkg")["year"].tolist() == [2023]

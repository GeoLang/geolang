import json
from types import SimpleNamespace

import geopandas as gpd
import pytest
from shapely.geometry import Point, box

from src.agents.tools.aggregate_by_region import aggregate_by_region
from src.agents.tools.buffer_clip_dissolve import buffer_clip_dissolve
from src.agents.tools.clip_layer import clip_layer
from src.agents.tools.cluster_points import cluster_points
from src.agents.tools.compare_layers import compare_layers
from src.agents.tools.find_nearest import find_nearest
from src.agents.tools.query_zonal_population import query_zonal_population
from src.agents.tools import run_qgis_algorithm as run_qgis_algorithm_module
from src.agents.tools.run_qgis_algorithm import run_qgis_algorithm
from src.agents.tools.score_sites import score_sites
from src.agents.tools.service_gap import service_gap
from src.agents.tools.spatial_join import spatial_join
from src.agents.tools.trade_area import trade_area
from src.agents.tools.voronoi import voronoi
from src.core.layer_files import write_source_values

AREAS_CREDIT = "Contains information from the city"
POINTS_CREDIT = "Contains information from the survey"
AREAS_DATASET = "dataset-areas"
POINTS_DATASET = "dataset-points"
AREA = box(7.40, 43.70, 7.46, 43.76)


@pytest.fixture(autouse=True)
def stub_services(monkeypatch):
    monkeypatch.setattr(
        "src.agents.tools.trade_area.isochrone_polygons",
        lambda *_: [{"geometry": AREA, "minutes": 10, "mode": "driving"}],
    )
    for tool in ("trade_area", "query_zonal_population"):
        monkeypatch.setattr(
            f"src.agents.tools.{tool}.population_inside", lambda *_: (100, "a census")
        )


def write_inputs(outputs, areas_credit, points_credits):
    areas = gpd.GeoDataFrame(
        {"name": ["west", "east"], "people": [10, 20]},
        geometry=[box(7.40, 43.70, 7.43, 43.76), box(7.42, 43.70, 7.46, 43.76)],
        crs="EPSG:4326",
    )
    points = gpd.GeoDataFrame(
        {"name": ["a", "b", "c", "d"], "kind": ["shop"] * 4},
        geometry=[
            Point(7.410, 43.72),
            Point(7.415, 43.73),
            Point(7.411, 43.74),
            Point(7.445, 43.73),
        ],
        crs="EPSG:4326",
    )
    if areas_credit:
        areas["ptolemy_attribution"] = areas_credit
        areas["ptolemy_dataset_id"] = AREAS_DATASET
    if points_credits:
        points["ptolemy_attribution"] = points_credits
        points["ptolemy_dataset_id"] = POINTS_DATASET
    areas.to_file(outputs / "areas.gpkg", driver="GPKG")
    points.to_file(outputs / "points.gpkg", driver="GPKG")


TOOLS_WITH_TWO_LAYERS = {
    "aggregate_by_region": lambda: aggregate_by_region(
        "areas.gpkg", "points.gpkg", output_filename="result"
    ),
    "clip_layer": lambda: clip_layer("points.gpkg", "areas.gpkg", "result"),
    "find_nearest": lambda: find_nearest(
        "points.gpkg", "areas.gpkg", output_filename="result"
    ),
    "score_sites": lambda: score_sites(
        sites_path="points.gpkg",
        criteria="competition",
        competitors_path="areas.gpkg",
        output_filename="result",
    ),
    "service_gap": lambda: service_gap(
        place_name="town",
        service_path="points.gpkg",
        boundary_path="areas.gpkg",
        output_filename="result",
    ),
    "spatial_join": lambda: spatial_join(
        "points.gpkg", "areas.gpkg", output_filename="result"
    ),
    "trade_area": lambda: trade_area(
        sites_path="points.gpkg",
        anchors="",
        demographics_path="areas.gpkg",
        demographics_columns="people:sum",
        output_filename="result",
    ),
    "voronoi": lambda: voronoi(
        "points.gpkg", boundary_path="areas.gpkg", output_filename="result"
    ),
}


def lines_in(path, source_column):
    layer = gpd.read_file(path)
    assert [column for column in layer.columns if source_column in column] == [source_column]
    assert layer[source_column].nunique(dropna=False) == 1
    return layer[source_column].iloc[0].split("\n")


def credits_in(path):
    return lines_in(path, "ptolemy_attribution")


def datasets_in(path):
    return lines_in(path, "ptolemy_dataset_id")


@pytest.mark.parametrize("tool", TOOLS_WITH_TWO_LAYERS)
def test_a_result_of_two_layers_has_the_credits_of_both(tool_outputs, tool):
    write_inputs(tool_outputs, AREAS_CREDIT, POINTS_CREDIT)

    TOOLS_WITH_TWO_LAYERS[tool]()

    assert sorted(credits_in(tool_outputs / "result.gpkg")) == [AREAS_CREDIT, POINTS_CREDIT]
    assert sorted(datasets_in(tool_outputs / "result.gpkg")) == [
        AREAS_DATASET,
        POINTS_DATASET,
    ]


@pytest.mark.parametrize("tool", TOOLS_WITH_TWO_LAYERS)
def test_a_result_of_layers_without_a_credit_has_no_credit_column(tool_outputs, tool):
    write_inputs(tool_outputs, None, None)

    TOOLS_WITH_TWO_LAYERS[tool]()

    assert "ptolemy_attribution" not in gpd.read_file(tool_outputs / "result.gpkg").columns


def test_every_part_of_a_comparison_has_both_credits(tool_outputs):
    for name, west, credit in (("a", 7.40, AREAS_CREDIT), ("b", 7.42, POINTS_CREDIT)):
        gpd.GeoDataFrame(
            {"ptolemy_attribution": [credit]},
            geometry=[box(west, 43.70, west + 0.04, 43.76)],
            crs="EPSG:4326",
        ).to_file(tool_outputs / f"{name}.gpkg", driver="GPKG")

    compare_layers("a.gpkg", "b.gpkg", output_filename="result")

    for part in ("intersection", "only_a", "only_b"):
        assert credits_in(tool_outputs / f"result_{part}.gpkg") == [
            AREAS_CREDIT,
            POINTS_CREDIT,
        ]


def test_cluster_hulls_and_zonal_population_have_the_credit_of_their_layer(tool_outputs):
    write_inputs(tool_outputs, AREAS_CREDIT, POINTS_CREDIT)

    cluster_points(
        "points.gpkg", method="kmeans", n_clusters=2, output_filename="clusters"
    )
    query_zonal_population("areas.gpkg", "town", output_filename="population")

    assert credits_in(tool_outputs / "clusters_hulls.gpkg") == [POINTS_CREDIT]
    assert credits_in(tool_outputs / "population.gpkg") == [AREAS_CREDIT]


def test_a_dissolve_has_each_credit_of_the_features_it_joined_once(tool_outputs):
    both = f"{AREAS_CREDIT}\n{POINTS_CREDIT}"
    write_inputs(tool_outputs, None, [POINTS_CREDIT, both, None, "too far away"])

    buffer_clip_dissolve(
        input_path="points.gpkg",
        center_lon=7.411,
        center_lat=43.73,
        buffer_km=2,
        dissolve_field="kind",
        output_filename="result",
    )

    assert sorted(credits_in(tool_outputs / "result.gpkg")) == [AREAS_CREDIT, POINTS_CREDIT]


class FakeQgisSession:
    processing = object()

    def algorithm_by_id(self, algorithm_id):
        types = {"INPUT": "source", "OVERLAY": "source", "LAYERS": "multilayer", "OUTPUT": "sink"}
        definitions = [
            SimpleNamespace(name=lambda name=name: name, type=lambda kind=kind: kind)
            for name, kind in types.items()
        ]
        return SimpleNamespace(
            parameterDefinitions=lambda: definitions,
            provider=lambda: SimpleNamespace(id=lambda: "native"),
        )

    def run(self, algorithm_id, parameters):
        output = gpd.GeoDataFrame(
            {"count": [1, 2], "ptolemy_attribution_2": ["renamed", None]},
            geometry=[AREA, AREA],
            crs="EPSG:4326",
        )
        driver = "GPKG" if parameters["OUTPUT"].endswith(".gpkg") else "GeoJSON"
        output.to_file(parameters["OUTPUT"], driver=driver)
        return {"OUTPUT": parameters["OUTPUT"]}


QGIS_INPUTS = {
    "two parameters": {"INPUT": "points.gpkg", "OVERLAY": "areas.gpkg|layername=areas"},
    "a list of layers": {"LAYERS": ["points.gpkg", "areas.gpkg"]},
}


@pytest.mark.parametrize("output", ["result.gpkg", "result.geojson"])
@pytest.mark.parametrize("inputs", QGIS_INPUTS.values(), ids=QGIS_INPUTS)
def test_a_qgis_result_has_the_credits_and_datasets_of_its_inputs(
    monkeypatch, tool_outputs, inputs, output
):
    monkeypatch.setattr(run_qgis_algorithm_module, "qgis_session", FakeQgisSession)
    write_inputs(tool_outputs, "Licence of l'Île", POINTS_CREDIT)

    result = run_qgis_algorithm("native:union", json.dumps(inputs), output)

    assert result.startswith("✅"), result
    assert credits_in(tool_outputs / output) == [POINTS_CREDIT, "Licence of l'Île"]
    assert datasets_in(tool_outputs / output) == [POINTS_DATASET, AREAS_DATASET]
    assert gpd.read_file(tool_outputs / output)["count"].tolist() == [1, 2]


def test_credits_go_into_the_named_table_only(tmp_path):
    path = tmp_path / "layers.gpkg"
    for table in ("first", "second"):
        gpd.GeoDataFrame({"fee": [1]}, geometry=[AREA], crs="EPSG:4326").to_file(
            path, layer=table, driver="GPKG"
        )

    write_source_values(path, {"ptolemy_attribution": AREAS_CREDIT}, "second")

    assert "ptolemy_attribution" not in gpd.read_file(path, layer="first").columns
    second = gpd.read_file(path, layer="second")
    assert second["ptolemy_attribution"].tolist() == [AREAS_CREDIT]


@pytest.mark.parametrize("tool", TOOLS_WITH_TWO_LAYERS)
def test_a_result_replaces_a_file_whose_layer_has_another_name(tool_outputs, tool):
    write_inputs(tool_outputs, None, None)
    gpd.GeoDataFrame({"old": [1]}, geometry=[AREA], crs="EPSG:4326").to_file(
        tool_outputs / "result.gpkg", layer="uploaded", driver="GPKG"
    )

    TOOLS_WITH_TWO_LAYERS[tool]()

    assert "old" not in gpd.read_file(tool_outputs / "result.gpkg").columns


def test_a_tool_can_write_onto_its_input(tool_outputs):
    write_inputs(tool_outputs, None, None)
    (tool_outputs / "points.gpkg").unlink()
    gpd.GeoDataFrame(
        {"name": ["inside", "outside"]},
        geometry=[Point(7.41, 43.72), Point(9, 9)],
        crs="EPSG:4326",
    ).to_file(tool_outputs / "points.gpkg", layer="uploaded", driver="GPKG")

    clip_layer("points.gpkg", "areas.gpkg", "points")

    assert gpd.read_file(tool_outputs / "points.gpkg")["name"].tolist() == ["inside"]

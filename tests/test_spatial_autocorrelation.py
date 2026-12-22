from types import SimpleNamespace

import geopandas as gpd
import pytest
import requests
from shapely.geometry import Polygon

from src.agents.agent_manager import PERSONA
from src.agents.tools.spatial_autocorrelation import spatial_autocorrelation
from src.core.tool_failures import is_tool_failure

HOT_SPOTS = {
    "columns": [
        {"name": "gi_star_z", "values": [2.9, 0.1, None]},
        {"name": "gi_star_p", "values": [0.004, 0.92, None]},
        {"name": "gi_star_significant_z", "values": [2.9, None, None]},
    ],
    "report": {
        "method": "getis_ord_gi_star",
        "value": "income",
        "feature_count": 2,
        "left_out_count": 1,
        "uncorrected_significant_count": 1,
        "hot_spot_count": 1,
        "cold_spot_count": 0,
    },
}


@pytest.fixture
def outputs(tool_outputs, monkeypatch):
    monkeypatch.setenv("GEODUKT_URL", "http://geodukt:8100")
    triangles = [
        Polygon([(west, 45), (west + 0.3, 45), (west, 45.3)]) for west in (7, 8, 9)
    ]
    gpd.GeoDataFrame(
        {"name": ["a", "b", "c"], "income": [5, 7, None]},
        geometry=triangles,
        crs="EPSG:4326",
    ).to_crs("EPSG:3857").to_file(tool_outputs / "tracts.gpkg", driver="GPKG")
    return tool_outputs


@pytest.fixture
def geodukt(monkeypatch):
    def answer(status, body):
        sent = []

        def post(url, json, headers, timeout):
            sent.append({"url": url, "json": json})
            return SimpleNamespace(
                status_code=status, json=lambda: body, text=str(body)
            )

        monkeypatch.setattr(requests, "post", post)
        return sent

    return answer


def test_centroids_and_one_column_are_sent_and_the_result_is_joined(outputs, geodukt):
    sent = geodukt(200, HOT_SPOTS)
    text = spatial_autocorrelation("tracts.gpkg", "income", neighbours=1)

    assert sent[0]["url"] == "http://geodukt:8100/statistics"
    request = sent[0]["json"]
    assert request["method"] == "getis_ord_gi_star"
    assert request["neighbours"] == {"nearest": 1}
    assert request["value"] == {"name": "income", "numbers": [5, 7, None]}
    assert request["locations"]["distance"] == "great_circle"
    assert request["locations"]["coordinates"][1] == pytest.approx([8.1, 45.1], abs=1e-9)

    written = gpd.read_file(outputs / "income_getis_ord_gi_star.gpkg")
    assert list(written["name"]) == ["a", "b", "c"]
    assert written["gi_star_significant_z"][0] == 2.9
    assert written["gi_star_significant_z"][1:].isna().all()
    assert "1 features in hot spots, 0 in cold spots" in text
    assert "1 features with no value or no geometry were left out" in text
    assert (
        "'Clusters|outputs/income_getis_ord_gi_star.gpkg|#9ca3af|gi_star_significant_z'"
        in text
    )


def test_no_column_to_shade_by_is_named_when_nothing_is_significant(outputs, geodukt):
    columns = [*HOT_SPOTS["columns"][:2], {"name": "gi_star_significant_z", "values": [None] * 3}]
    geodukt(200, {**HOT_SPOTS, "columns": columns})
    text = spatial_autocorrelation("tracts.gpkg", "income", output_filename="spots")
    assert "'Clusters|outputs/spots.gpkg|#9ca3af'" in text


def test_morans_i_answers_in_text_and_writes_no_layer(outputs, geodukt):
    report = {
        "method": "morans_i",
        "left_out_count": 0,
        "moran": {"i": 0.199, "expected": -0.006, "z": 5.62, "p": 1.9e-8},
    }
    geodukt(200, {"columns": [], "report": report})
    before = set(outputs.iterdir())
    text = spatial_autocorrelation("tracts.gpkg", "income", method="morans_i")
    assert text == "Nearby features have similar income (Moran's I 0.199, z 5.62, p 1.9e-08)."
    assert set(outputs.iterdir()) == before


@pytest.mark.parametrize(
    "column, expected", [("wealth", "name, income"), ("name", "number columns are: income")]
)
def test_a_column_that_cannot_be_tested_is_an_error_with_the_choices(
    outputs, geodukt, column, expected
):
    sent = geodukt(200, HOT_SPOTS)
    text = spatial_autocorrelation("tracts.gpkg", column)
    assert is_tool_failure(text)
    assert expected in text
    assert not sent


def test_the_reason_geodukt_gives_reaches_the_model(outputs, geodukt):
    geodukt(400, "3 features have every other feature as a neighbour")
    text = spatial_autocorrelation("tracts.gpkg", "income")
    assert is_tool_failure(text)
    assert "3 features have every other feature as a neighbour" in text


def test_the_prompt_sends_hot_spots_of_a_value_to_this_tool():
    assert "'hot spots of income'" in PERSONA
    assert "identify hotspots" not in PERSONA

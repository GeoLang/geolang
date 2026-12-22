from types import SimpleNamespace

import geopandas as gpd
import pytest
import requests
from shapely.geometry import Polygon

from src.agents.agent_manager import PERSONA
from src.agents.tools.regression import regression
from src.core.tool_failures import is_tool_failure
from tests.georgia import georgia_counties

MORAN = {"i": 0.012, "expected": -0.006, "z": 0.5, "p": 0.62}


@pytest.fixture
def georgia(tool_outputs, monkeypatch):
    monkeypatch.setenv("GEODUKT_URL", "http://geodukt:8100")
    counties = georgia_counties()
    counties.geometry = [
        Polygon([(point.x - 0.02, point.y - 0.01), (point.x + 0.02, point.y - 0.01), (point.x, point.y + 0.02)])
        for point in counties.geometry
    ]
    counties.to_crs("EPSG:3857").to_file(tool_outputs / "georgia.gpkg", driver="GPKG")
    return counties


@pytest.fixture
def geodukt(monkeypatch):
    def answer(body, status=200):
        sent = []

        def post(url, json, headers, timeout):
            sent.append({"url": url, "json": json})
            return SimpleNamespace(status_code=status, json=lambda: body, text=str(body))

        monkeypatch.setattr(requests, "post", post)
        return sent

    return answer


def gwr_answer(significant_poverty: list) -> dict:
    names = ["intercept", "PctRural", "PctPov"]
    return {
        "columns": [
            {"name": "gwr_significant_intercept", "values": [float(row) for row in range(159)]},
            {"name": "gwr_significant_PctRural", "values": [None] * 159},
            {"name": "gwr_significant_PctPov", "values": significant_poverty},
            {"name": "gwr_standardized_residual", "values": [0.5] * 159},
        ],
        "report": {
            "method": "gwr",
            "feature_count": 159,
            "left_out_count": 0,
            "bandwidth_kind": "adaptive",
            "bandwidth": 92.0,
            "bandwidth_search": {"is_near_upper_limit": False},
            "variables": [
                {
                    "name": name,
                    "minimum_coefficient": -0.5413,
                    "median_coefficient": -0.251,
                    "maximum_coefficient": -0.052,
                    "significant_count": 57,
                }
                for name in names
            ],
            "category_references": [],
            "r_squared": 0.592,
            "aicc": 896.36,
            "critical_t": 2.6022,
            "high_condition_number_count": 0,
            "high_vif_count": 0,
            "residual_moran": MORAN,
        },
    }


def test_gwr_sends_centroids_and_the_chosen_columns_and_joins_the_result(
    georgia, geodukt, tool_outputs
):
    sent = geodukt(gwr_answer([-0.4, -0.3, *[None] * 157]))
    text = regression("georgia.gpkg", "PctBach", ["PctRural", "PctPov"], model="gwr")

    assert sent[0]["url"] == "http://geodukt:8100/statistics"
    request = sent[0]["json"]
    assert request["method"] == "gwr"
    assert request["bandwidth"] == {"search": "aicc"}
    assert request["kernel"] == "bisquare"
    assert request["bandwidth_kind"] == "adaptive"
    assert request["dependent"] == {"name": "PctBach", "numbers": georgia["PctBach"].tolist()}
    assert [column["name"] for column in request["explanatory"]] == ["PctRural", "PctPov"]
    assert "PctBlack" not in str(request)
    centroid = georgia.geometry[1].centroid
    assert request["locations"]["coordinates"][1] == pytest.approx(
        [centroid.x, centroid.y], abs=1e-6
    )

    written = gpd.read_file(tool_outputs / "PctBach_gwr.gpkg")
    assert len(written) == 159
    assert written["PctBlack"].tolist() == georgia["PctBlack"].tolist()
    assert written["gwr_significant_PctPov"][:2].tolist() == [-0.4, -0.3]
    assert written["gwr_significant_PctPov"][2:].isna().all()
    assert "at or above 2.60" in text
    assert "PctPov: local coefficient -0.5413 to -0.052" in text
    assert "'Regression|outputs/PctBach_gwr.gpkg|#9ca3af|gwr_significant_PctPov'" in text


def test_the_residuals_are_shaded_when_no_variable_has_two_significant_values(georgia, geodukt):
    geodukt(gwr_answer([-0.4, *[None] * 158]))
    text = regression("georgia.gpkg", "PctBach", ["PctPov"], model="gwr", bandwidth=90)
    assert "|gwr_standardized_residual'" in text
    assert "Columns to shade by" not in text


def test_ols_reads_text_and_named_codes_as_categories(tool_outputs, geodukt, monkeypatch):
    monkeypatch.setenv("GEODUKT_URL", "http://geodukt:8100")
    layer = gpd.GeoDataFrame(
        {"rent": [1.0, 2.0, None], "zone": [1, 2, 2], "use": ["shop", None, "home"], "rooms": [1, 2, 3]},
        geometry=gpd.points_from_xy([7, 8, 9], [45, 45, 45]),
        crs="EPSG:4326",
    )
    layer.to_file(tool_outputs / "flats.gpkg", driver="GPKG")
    variable = {"coefficient": 1.5, "p": 0.01, "robust_p": 0.02, "vif": None}
    sent = geodukt(
        {
            "columns": [{"name": "ols_standardized_residual", "values": [0.1, -0.1, None]}],
            "report": {
                "method": "ols",
                "left_out_count": 1,
                "variables": [
                    {"name": "intercept", **variable, "robust_p": None},
                    {"name": "rooms", **variable, "vif": 9.0},
                ],
                "category_references": [{"column": "zone", "reference": "2"}],
                "r_squared": 0.485,
                "adjusted_r_squared": 0.475,
                "aicc": 908.319,
                "koenker_p": 0.01,
                "residual_moran": {**MORAN, "i": 0.092, "z": 2.9, "p": 0.003},
            },
        }
    )
    text = regression("flats.gpkg", "rent", ["zone", "use", "rooms"], categories=["zone"])

    request = sent[0]["json"]
    assert request["dependent"]["numbers"] == [1.0, 2.0, None]
    assert request["explanatory"] == [
        {"name": "zone", "categories": ["1", "2", "2"]},
        {"name": "use", "categories": ["shop", None, "home"]},
        {"name": "rooms", "numbers": [1.0, 2.0, 3.0]},
    ]
    assert "bandwidth" not in request
    assert "rooms: coefficient 1.5, p 0.01, robust p 0.02" in text
    assert "rooms repeat what other variables give" in text
    assert "The zone coefficients are differences from 2." in text
    assert "The residuals are clustered (Moran's I 0.092, p 0.003). 1 features" in text
    assert "'Regression|outputs/rent_ols.gpkg|#9ca3af|ols_standardized_residual'" in text


@pytest.mark.parametrize(
    "dependent, explanatory, expected",
    [
        ("PctBach", ["wealth"], "no column wealth. It has: AreaKey"),
        ("name", ["PctPov"], "name is not a number column"),
    ],
)
def test_a_column_that_cannot_be_fitted_is_an_error(
    georgia, geodukt, dependent, explanatory, expected
):
    sent = geodukt({})
    text = regression("georgia.gpkg", dependent, explanatory)
    assert is_tool_failure(text)
    assert expected in text
    assert not sent


def test_the_reason_geodukt_gives_reaches_the_model(georgia, geodukt):
    geodukt("20001 features have every value, and the limit is 20000", status=400)
    text = regression("georgia.gpkg", "PctBach", ["PctPov"], model="gwr")
    assert is_tool_failure(text)
    assert "the limit is 20000" in text


def test_the_prompt_sends_explanations_to_this_tool():
    assert "which columns explain or predict another column, use regression" in PERSONA

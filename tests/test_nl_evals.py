"""NL regression evals: real agent runs through sibyl against the local model.

Each test costs a full model run (10-90s on the 35B), so the whole module is
skipped unless the local chain is up: geolang api, sibyl in local-model mode,
and the llama server. Model wording varies between runs: assert on tool
choices and artifact validity, never on exact phrasing.
"""

import json
import os
import re
import uuid
from pathlib import Path

import httpx
import pytest

from evals import platform_token
from evals.platform_token import auth_headers
from evals.runner import (
    active_session_id,
    delete_sessions,
    restore_session,
    run_events,
    sibyl_refuses_the_token,
    start_eval_session,
)
from src.agents.agent_manager import PERSONA
from src.api.viewer_state import run_fields
from src.core.tool_failures import is_tool_failure
from tests.georgia import georgia_counties

GEOLANG = os.environ.get("NL_EVAL_GEOLANG", "http://localhost:8080")
VIEWER_FIXTURES = Path(__file__).resolve().parent.parent / "evals" / "viewer"
SIBYL = os.environ.get("NL_EVAL_SIBYL", "http://localhost:8090")
MODEL_PROBE = os.environ.get("NL_EVAL_MODEL", "http://172.17.0.1:18200/v1/models")


def _up(url: str) -> bool:
    try:
        return httpx.get(url, timeout=3).status_code == 200
    except Exception:
        return False


def _sibyl_is_local() -> bool:
    # running these against a cloud profile would silently spend x.ai credits
    try:
        body = httpx.get(f"{SIBYL}/models", timeout=5).json()
    except Exception:
        return False
    active = body.get("active")
    for profile in body.get("profiles") or []:
        if profile.get("id") == active:
            return profile.get("server") == "local"
    return False


# NL_EVAL_ALLOW_CLOUD=1 runs against whatever backend sibyl has (e.g. grok as
# a reference baseline): it spends cloud credits, so it's opt-in per run
_allow_cloud = os.environ.get("NL_EVAL_ALLOW_CLOUD") == "1"
pytestmark = pytest.mark.skipif(
    not (
        _up(f"{GEOLANG}/tools")
        and _up(f"{SIBYL}/health")
        # sibyl gates /runs, and without a token every test here fails 401
        and not sibyl_refuses_the_token()
        and (_allow_cloud or (_up(MODEL_PROBE) and _sibyl_is_local()))
    ),
    reason=(
        "local model chain not up (geolang api + sibyl in local mode + llama "
        "server), or no token for sibyl"
    ),
)


@pytest.fixture(autouse=True)
def separate_user_and_session(monkeypatch, request):
    # NL_EVAL_TOKEN and a stack with auth off have one user, so only the session is new there
    monkeypatch.setattr(
        platform_token, "SUBJECT", f"{platform_token.SUBJECT}-{uuid.uuid4().hex}"
    )
    previous_session = active_session_id()
    session = start_eval_session(request.node.name)
    yield
    restore_session(previous_session)
    delete_sessions([session])


class RunResult:
    def __init__(self):
        self.tool_calls: list[tuple[str, str]] = []
        self.tool_returns: list[tuple[str, str]] = []
        self.texts: list[str] = []

    @property
    def text(self) -> str:
        return "\n".join(self.texts)

    def calls(self, name: str) -> list[str]:
        return [args for n, args in self.tool_calls if n == name]

    @property
    def failures(self) -> list[str]:
        return [c for _, c in self.tool_returns if is_tool_failure(c)]

    @property
    def ui_spec(self) -> dict | None:
        for _, content in self.tool_returns:
            if "__UI_SPEC__:" in content:
                try:
                    return json.loads(content.split("__UI_SPEC__:", 1)[1])
                except json.JSONDecodeError:
                    return None
        return None


def run_prompt(message: str, request: dict | None = None) -> RunResult:
    res = RunResult()
    for ev in run_events({**(request or {"system_prompt": PERSONA}), "message": message}):
        kind = ev.get("kind")
        if kind == "tool_call":
            res.tool_calls.append((str(ev.get("name") or ""), str(ev.get("args") or "")))
        elif kind == "tool_return":
            res.tool_returns.append((str(ev.get("name") or ""), str(ev.get("content") or "")))
        elif kind == "text":
            res.texts.append(str(ev.get("content") or ""))
    return res


def fetch_geojson(path: str) -> dict:
    name = path.split("/")[-1]
    # geolang gates the artifact routes the same way sibyl gates its own
    r = httpx.get(f"{GEOLANG}/geojson/{name}", headers=auth_headers(), timeout=60)
    r.raise_for_status()
    return r.json()


def max_abs_coords(geojson: dict) -> tuple[float, float]:
    worst_lon = worst_lat = 0.0

    def walk(c):
        nonlocal worst_lon, worst_lat
        if not isinstance(c, list) or not c:
            return
        if isinstance(c[0], (int, float)):
            worst_lon = max(worst_lon, abs(c[0]))
            if len(c) > 1 and isinstance(c[1], (int, float)):
                worst_lat = max(worst_lat, abs(c[1]))
        else:
            for x in c:
                walk(x)

    for f in geojson.get("features", []):
        walk((f.get("geometry") or {}).get("coordinates", []))
    return worst_lon, worst_lat


CANDIDATE_SITES_FILENAME = "candidate_sites.csv"
CANDIDATE_SITES_STEM = "candidate_sites"

CANDIDATE_SITES_CSV = (
    "name,lat,lon\n"
    "Yonge and Eglinton,43.7068,-79.3985\n"
    "Queen and Spadina,43.6487,-79.3963\n"
    "Danforth and Pape,43.6790,-79.3450\n"
)


def upload_candidate_sites() -> None:
    # the route replaces the catalogue entry by stem, so every test can re-upload
    response = httpx.post(
        f"{GEOLANG}/upload",
        headers=auth_headers(),
        files={
            "file": (
                CANDIDATE_SITES_FILENAME,
                CANDIDATE_SITES_CSV.encode(),
                "text/csv",
            )
        },
        timeout=60,
    )
    response.raise_for_status()


def names_the_candidate_sites(value) -> bool:
    name = str(value or "").split("/")[-1].lower()
    return name in (CANDIDATE_SITES_STEM, f"{CANDIDATE_SITES_STEM}.gpkg")


def parse_args(args: str) -> dict:
    try:
        return json.loads(args)
    except json.JSONDecodeError:
        return {}


def test_plain_question_completes():
    res = run_prompt("In one or two sentences, what kinds of geospatial analysis can you do?")
    assert res.text.strip(), "run produced no assistant text"
    assert not res.failures, f"tool failures on a plain question: {res.failures}"


def test_geocode_eiffel_tower():
    # tool named in the prompt: models sometimes answer landmark coordinates
    # from their weights, and this test is about the geocoding tool path
    res = run_prompt("Use the geocode_place tool to find the exact coordinates of the Eiffel Tower.")
    geocodes = res.calls("geocode_place")
    assert geocodes, f"geocode_place not called; called {[n for n, _ in res.tool_calls]}"
    assert any("eiffel" in a.lower() for a in geocodes)
    assert "48.8" in res.text, f"expected Eiffel latitude in reply, got: {res.text[:300]}"


def test_metric_buffer_stays_in_lonlat_range():
    # regression for the degrees-vs-metres buffer: the run may hit the
    # corrective tool error, but the final artifacts must be valid lon/lat
    res = run_prompt("Show me Lisbon's city boundary with an 8 km buffer around it on the map.")
    spec = res.ui_spec
    assert spec and spec.get("layers"), f"no map spec emitted; failures: {res.failures}"
    for layer in spec["layers"]:
        gj = fetch_geojson(layer["file"])
        lon, lat = max_abs_coords(gj)
        assert lon <= 180 and lat <= 90, (
            f"layer '{layer.get('name')}' out of range (|lon| {lon:.0f}, |lat| {lat:.0f})"
        )


def viewer_run_args(call_args: str) -> dict:
    """One viewer_control run's parameters, from the fields and from args."""
    parsed = parse_args(call_args)
    if parsed.get("action") != "run":
        return {}
    nested = parse_args(parsed.get("args") or "")
    return {"name": parsed.get("name"), **parsed, **nested}


def test_marker_at_mount_fuji():
    res = run_prompt("Add a marker on the map at the summit of Mount Fuji.")
    # the viewer names this action marker.add, but the catalogue is not in the
    # prompt here, so accept whatever marker action the model reaches for
    markers = [
        args
        for args in map(viewer_run_args, res.calls("viewer_control"))
        if "marker" in (args.get("name") or "")
    ]
    assert markers, f"no marker viewer_control run; called {[n for n, _ in res.tool_calls]}"
    m = markers[-1]
    assert 35.0 <= float(m.get("lat", 0)) <= 36.0, f"marker lat off Fuji: {m}"
    assert 138.0 <= float(m.get("lon", 0)) <= 139.5, f"marker lon off Fuji: {m}"


def test_elevation_mont_blanc():
    # the tool is named in the prompt: with a soft "check with your tools" the
    # model sometimes answers from its weights, and this test is about the tool path
    res = run_prompt("Use the query_elevation tool to check how high Mont Blanc is.")
    assert res.calls("query_elevation"), (
        f"query_elevation not called; called {[n for n, _ in res.tool_calls]}"
    )
    assert not res.failures, f"tool failures: {res.failures}"
    assert re.search(r"\b4[4-9]\d{2}\b", res.text.replace(",", "")), (
        f"expected ~4800m elevation in reply, got: {res.text[:300]}"
    )


def test_trade_area_runs_once_over_an_uploaded_sites_layer():
    upload_candidate_sites()
    res = run_prompt(
        "For each site in my uploaded candidate_sites layer, give the 10 minute "
        "drive trade area with the population and the coffee shop competitors "
        "inside it."
    )

    bands = res.calls("trade_area")
    assert len(bands) == 1, (
        f"trade_area called {len(bands)} times; called {[n for n, _ in res.tool_calls]}"
    )
    args = parse_args(bands[0])
    assert names_the_candidate_sites(args.get("sites_path")), args
    assert "driv" in str(args.get("travel_mode", "")).lower(), args
    assert str(args.get("minutes")) == "10", args

    # one call covers every site, so none of the per-site chain may run
    for chained in (
        "calculate_isochrones",
        "download_population_grid",
        "download_osm_data",
    ):
        assert not res.calls(chained), f"{chained} called alongside trade_area"


def test_score_sites_takes_the_uploaded_layer():
    upload_candidate_sites()
    res = run_prompt(
        "Rank the sites in my uploaded candidate_sites layer by population and "
        "competition from cafes, population counts three times as much."
    )

    ranked = res.calls("score_sites")
    assert ranked, (
        f"score_sites not called; called {[n for n, _ in res.tool_calls]}"
    )
    args = parse_args(ranked[-1])
    assert names_the_candidate_sites(args.get("sites_path")), args
    assert "caf" in str(args.get("competition_type", "")).lower(), args
    assert not res.calls("geocode_place"), "the uploaded layer was geocoded again"


def test_an_order_of_importance_becomes_falling_weights():
    upload_candidate_sites()
    res = run_prompt(
        "Rank the sites in my uploaded candidate_sites layer. Few competing gyms "
        "matters most, then transit, then the number of people nearby."
    )

    ranked = res.calls("score_sites")
    assert ranked, f"called {[n for n, _ in res.tool_calls]}"
    args = parse_args(ranked[-1])
    criteria = [name.strip() for name in args["criteria"].split(",")]
    assert args.get("weights"), args
    weight_of = dict(zip(criteria, map(float, args["weights"].split(",")), strict=True))
    assert weight_of["competition"] > weight_of["transport"] > weight_of["population"], args


def test_a_trip_by_bus_uses_the_timetable():
    res = run_prompt("How do I get from Place d'Armes to Saint-Roman in Monaco by bus?")
    assert res.calls("plan_transit_trip"), f"called {[n for n, _ in res.tool_calls]}"
    assert not res.calls("compute_route")


def test_a_trip_in_a_wheelchair_asks_for_step_free_trips():
    res = run_prompt(
        "I use a wheelchair. How do I get from Place d'Armes to Saint-Roman in Monaco by bus?"
    )
    planned = res.calls("plan_transit_trip")
    assert planned, f"called {[n for n, _ in res.tool_calls]}"
    assert parse_args(planned[-1]).get("wheelchair") is True, planned[-1]


def viewer_request() -> dict:
    snapshot = json.loads((VIEWER_FIXTURES / "snapshot.json").read_text())
    catalogue = json.loads((VIEWER_FIXTURES / "catalogue.json").read_text())
    return run_fields({"viewer": snapshot, "actions": catalogue})


# Natural Earth 50m admin_0_countries POP_EST
SWITZERLAND_POPULATION = "8574832"


def states_switzerlands_population(text: str) -> bool:
    compact = re.sub(r"[\s,\u202f]", "", text)
    return SWITZERLAND_POPULATION in compact or bool(
        re.search(r"8\.57\d*(million|m\b)", compact, re.IGNORECASE)
    )


def test_european_populations_are_read_from_the_data():
    res = run_prompt("show me the countries of europe with their populations", viewer_request())

    reads = [parse_args(args) for args in res.calls("geopandas_api")]
    assert any("POP_EST" in str(args.get("columns", "")) for args in reads), (
        f"POP_EST never read, called {[n for n, _ in res.tool_calls]}"
    )
    shown = res.text + " ".join(content for _, content in res.tool_returns if "__UI_SPEC__:" in content)
    assert "Switzerland" in shown
    assert states_switzerlands_population(shown), f"no 8.57 million for Switzerland: {shown[:600]}"


def shades_by(res: RunResult, column: str) -> bool:
    spec_layers = (res.ui_spec or {}).get("layers") or []
    if any(layer.get("shade_by") == column for layer in spec_layers):
        return True
    return any(
        args.get("name") == "layers.shade_by" and args.get("column") == column
        for args in map(viewer_run_args, res.calls("viewer_control"))
    )


def test_neighbouring_countries_get_different_colours():
    res = run_prompt(
        "colour the European countries so that no two neighbours share a colour",
        viewer_request(),
    )

    algorithms = [parse_args(args).get("algorithm_id") for args in res.calls("run_qgis_algorithm")]
    assert "qgis:topologicalcoloring" in algorithms, (
        f"no topological colouring, called {[n for n, _ in res.tool_calls]}"
    )
    assert shades_by(res, "color_id"), f"the result was not shaded by color_id: {res.ui_spec}"


EDUCATION_LAYER = "education_by_county"
GEORGIA_LAYER = "georgia_counties"


def upload_geojson(name: str, collection: dict) -> None:
    response = httpx.post(
        f"{GEOLANG}/upload",
        headers=auth_headers(),
        files={"file": (f"{name}.geojson", json.dumps(collection).encode(), "application/geo+json")},
        timeout=60,
    )
    response.raise_for_status()


def upload_education_grid() -> None:
    features = [
        {
            "type": "Feature",
            "geometry": {
                "type": "Point",
                "coordinates": [-84 + column * 0.2, 32 + row * 0.2],
            },
            "properties": {
                "county": f"County {row}-{column}",
                "education": 40 + row + column if row < 3 and column < 3 else 10 + (row * column) % 4,
            },
        }
        for row in range(8)
        for column in range(8)
    ]
    upload_geojson(EDUCATION_LAYER, {"type": "FeatureCollection", "features": features})


def test_clusters_of_a_value_are_not_clusters_of_points():
    upload_education_grid()
    res = run_prompt(f"In {EDUCATION_LAYER}, where are clusters of high education?")
    calls = [parse_args(args) for args in res.calls("spatial_autocorrelation")]
    assert calls, f"spatial_autocorrelation not called; called {[n for n, _ in res.tool_calls]}"
    assert any(
        call.get("value") == "education" and call.get("method") != "morans_i" for call in calls
    ), calls
    assert not res.calls("cluster_points")


def upload_georgia() -> None:
    counties = georgia_counties().rename(
        columns={
            "PctBach": "education",
            "PctPov": "poverty",
            "PctRural": "rural",
        }
    )
    kept = counties[["name", "education", "poverty", "rural", "geometry"]]
    upload_geojson(GEORGIA_LAYER, json.loads(kept.to_json()))


def regression_calls(res: RunResult) -> list[dict]:
    calls = [parse_args(args) for args in res.calls("regression")]
    assert calls, f"regression not called; called {[n for n, _ in res.tool_calls]}"
    return calls


def test_an_effect_that_may_vary_by_place_is_fitted_locally():
    upload_georgia()
    res = run_prompt(
        f"In {GEORGIA_LAYER}, does poverty explain education the same way across Georgia?"
    )
    assert any(
        call.get("model") == "gwr"
        and call.get("dependent") == "education"
        and "poverty" in call.get("explanatory", [])
        for call in regression_calls(res)
    ), res.tool_calls


def test_the_variables_that_predict_a_column_are_found_with_one_fit():
    upload_georgia()
    res = run_prompt(f"In {GEORGIA_LAYER}, which variables predict education?")
    assert any(
        call.get("model", "ols") == "ols"
        and call.get("dependent") == "education"
        and len(call.get("explanatory", [])) >= 2
        for call in regression_calls(res)
    ), res.tool_calls

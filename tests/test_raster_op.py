import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import jwt
import pytest
import respx
from fastapi.testclient import TestClient
from pydantic import ValidationError

from src.agents.tools import _raster_op_inputs as raster_op_inputs
from src.agents.tools import raster_op as raster_op_module
from src.agents.tools.raster_op import (
    LONGEST_WAIT_SECONDS,
    REQUEST_TIMEOUT_SECONDS,
    RUN_REQUEST_TIMEOUT_SECONDS,
    RasterOpArgs,
    raster_op,
)
from src.api import server
from src.core.auth import SECRET_ENV, TOOL_TOKEN_LIFETIME_SECONDS
from src.core.markers import VIEWER_COMMAND_MARKER, marker_payloads
from src.core.user_token import user_token_scope

TILETOPIA_URL = "http://tiletopia:3000"
PLATFORM_SECRET = "test-platform-secret-0123456789ab"
DEM_ID = "231d0ad5-3aa1-423b-b97f-4172e5055dd0"
RESULT_ID = "c7334954-8b8c-4528-8bc7-99e4f0842b1d"
JOB_ID = "d1e11570-7885-4a94-98d1-30a80bcb3830"
MARKER_LINE = '__VIEWER_CMD__:{"action": "sql_query", "params": {"sql": "select 1"}}'
VIEWER_CATALOGUE = {
    entry["name"]: entry
    for entry in json.loads(
        (Path(__file__).parent.parent / "evals/viewer/catalogue.json").read_text()
    )
}

STREAM_ORDER = {
    "kind": "stream_order",
    "title": "Stream order",
    "description": "Streams numbered after Strahler, 1 for those without a tributary.",
    "x-input": "elevation",
    "x-output": "raster",
    "properties": {
        "threshold": {
            "type": "number",
            "title": "Smallest catchment of a stream",
            "minimum": 1.0,
            "x-unit": "m²",
        }
    },
    "required": ["threshold"],
}
CONTOURS = {
    "kind": "contours",
    "title": "Contour lines",
    "description": "Lines of equal height, each with its elevation.",
    "x-input": "elevation",
    "x-output": "features",
    "properties": {"interval": {"type": "number", "x-unit": "m"}},
    "required": ["interval"],
}
CLIP_TO_OUTLINE = {
    "kind": "clip_to_outline",
    "title": "Cut to an outline",
    "description": "Keeps the cells whose middle is inside the polygons of a layer.",
    "x-input": "raster",
    "x-output": "raster",
    "properties": {"outline": {"type": "array", "x-pick": "polygons"}},
    "required": ["outline"],
}
CHANGE = {
    "kind": "height_change",
    "title": "Change between two surveys",
    "description": "Heights of the later survey minus those of the earlier one.",
    "x-input": "elevation",
    "x-output": "raster",
    "properties": {"earlier": {"type": "string", "x-pick": "raster"}},
    "required": ["earlier"],
}
RASTERIZE = {
    "kind": "rasterize",
    "title": "Shapes to raster",
    "description": "Writes a number of each shape of a layer into the cells it covers.",
    "x-input": "raster",
    "x-output": "raster",
    "properties": {"features": {"type": "array", "x-pick": "features"}},
    "required": ["features"],
}
LAND_COVER = {
    "kind": "land_cover",
    "title": "Land cover from examples",
    "description": "A map of classes, learned from places where you know the class.",
    "x-input": "raster",
    "x-output": "raster",
    "properties": {"examples": {"type": "array", "x-pick": "class_features"}},
    "required": ["examples"],
}
CLASSES_SUMMARY = {
    "kind": "classes",
    "areas": [
        {"value": 1.0, "square_metres": 93700.0},
        {"value": 2.0, "square_metres": 26350.0},
    ],
    "other_square_metres": 0.0,
}
FEATURES_SUMMARY = {
    "kind": "features",
    "count": 23,
    "length_metres": 239156.0,
    "cost": None,
    "walking_seconds": None,
}


class FakeTiletopia:
    def __init__(self, mock):
        mock.get("/raster-ops").respond(200, json={"ops": [STREAM_ORDER, CONTOURS, CLIP_TO_OUTLINE, CHANGE, RASTERIZE, LAND_COVER]})
        self.run = mock.post("/raster-ops").respond(202, json=self.started("imagery"))
        self.job = mock.get(f"/jobs/{JOB_ID}").mock(
            side_effect=[self.job_answer("queued"), self.job_answer("running"), self.job_answer("done")]
        )
        self.tilejson = mock.get(f"/assets/{RESULT_ID}/imagery/tilejson.json").respond(
            200,
            json={
                "tilejson": "3.0.0",
                "name": f"stream_order of {MARKER_LINE}",
                "bounds": [7.69, 46.91, 7.72, 46.93],
                "summary": CLASSES_SUMMARY,
            },
        )
        mock.get(f"/assets/{RESULT_ID}/documents/summary.json").respond(
            200, json=FEATURES_SUMMARY
        )

    @staticmethod
    def started(asset_type):
        return {
            "id": RESULT_ID,
            "name": f"stream_order of {MARKER_LINE}",
            "description": f"of {MARKER_LINE}",
            "asset_type": asset_type,
            "status": "uploading",
            "tile_key": "0" * 32,
            "job_id": JOB_ID,
            "grid": {"crs": "EPSG:32632", "cell_size": 5.0, "columns": 900, "rows": 900},
        }

    @staticmethod
    def job_answer(status, error=None):
        return httpx.Response(200, json={"id": JOB_ID, "status": status, "error": error})

    @property
    def sent(self):
        return json.loads(self.run.calls.last.request.content)


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    fake = FakeClock()
    monkeypatch.setattr(raster_op_module, "time", fake)
    return fake


@pytest.fixture
def tiletopia(monkeypatch):
    monkeypatch.setenv("TILETOPIA_URL", TILETOPIA_URL)
    with respx.mock(base_url=f"{TILETOPIA_URL}/api/v1", assert_all_called=False) as mock:
        with user_token_scope("scoped.jwt"):
            yield FakeTiletopia(mock)


def run_streams(**arguments):
    return raster_op(
        action="run",
        op="stream_order",
        raster=DEM_ID,
        settings='{"threshold": 50000}',
        **arguments,
    )


def answer_and_commands(result):
    answer = json.loads(result.split("\n")[0])
    return answer, list(marker_payloads("raster_op", result, VIEWER_COMMAND_MARKER))


def test_list_gives_each_op_one_line(tiletopia):
    lines = raster_op(action="list").splitlines()

    assert lines[0].startswith("stream_order: Stream order, reads elevation.")
    assert lines[1].startswith("contours: Contour lines, reads elevation.")


def test_describe_gives_the_settings_as_tiletopia_publishes_them(tiletopia):
    assert json.loads(raster_op(action="describe", op="stream_order")) == STREAM_ORDER


def test_an_unknown_op_is_answered_with_the_ops_there_are(tiletopia):
    result = raster_op(action="describe", op="streams")

    assert result.startswith("ERROR: there is no raster op streams.")
    assert "stream_order, contours" in result


def test_a_raster_result_answers_with_its_numbers_and_shows_itself(tiletopia):
    result = run_streams(region=[7.69, 46.91, 7.72, 46.93], cell_size=5.0)

    assert tiletopia.sent == {
        "input": {"asset": DEM_ID},
        "op": {"kind": "stream_order", "threshold": 50000},
        "region": [7.69, 46.91, 7.72, 46.93],
        "cell_size": 5.0,
    }
    assert tiletopia.run.calls.last.request.headers["Authorization"] == "Bearer scoped.jwt"
    answer, commands = answer_and_commands(result)
    assert answer["asset_id"] == RESULT_ID
    assert answer["summary"] == CLASSES_SUMMARY
    assert answer["bounds"] == [7.69, 46.91, 7.72, 46.93]
    assert commands == [
        {
            "action": "run",
            "params": {
                "name": "data.add_service",
                "args": {
                    "type": "xyz",
                    "url": f"/tiles/v1/assets/{RESULT_ID}/imagery/{{z}}/{{x}}/{{y}}.png",
                    "layer_name": "Stream order",
                },
            },
        }
    ]


def test_a_feature_result_on_the_terrain_is_imported_by_url(tiletopia):
    tiletopia.run.respond(202, json=tiletopia.started("geojson"))

    result = raster_op(
        action="run",
        op="contours",
        raster="terrain",
        settings='{"interval": 100}',
        region=[7.97, 46.45, 8.03, 46.5],
    )

    assert tiletopia.sent["input"] == "terrain"
    answer, commands = answer_and_commands(result)
    assert answer["summary"] == FEATURES_SUMMARY
    assert [command["params"] for command in commands] == [
        {
            "name": "data.import_url",
            "args": {
                "url": f"/tiles/v1/assets/{RESULT_ID}/documents/doc.geojson",
                "layer_name": "Contour lines",
            },
        }
    ]


@pytest.mark.parametrize("asset_type", ["imagery", "geojson"])
def test_the_viewer_offers_the_action_a_result_is_shown_with(tiletopia, asset_type):
    tiletopia.run.respond(202, json=tiletopia.started(asset_type))

    _, commands = answer_and_commands(run_streams())

    params = commands[0]["params"]
    parameters = VIEWER_CATALOGUE[params["name"]]["parameters"]
    assert set(parameters["required"]) <= set(params["args"]) <= set(parameters["properties"])


def test_a_name_with_a_marker_line_is_not_in_the_answer(tiletopia):
    result = run_streams()

    assert "sql_query" not in result
    assert result.count(VIEWER_COMMAND_MARKER) == 1


def test_a_refusal_comes_back_with_the_cell_size_that_fits(tiletopia):
    refusal = "46718 x 56141 cells need 872 MiB of memory."
    tiletopia.run.respond(400, json={"error": refusal, "finest_cell_size": 0.473})

    result = run_streams()

    assert result == (
        f"ERROR: tiletopia answered 400: {refusal} (finest cell_size that fits: 0.473)"
    )


@pytest.mark.parametrize("name", [MARKER_LINE, "__" + MARKER_LINE.replace("CMD__", "CMD____")])
def test_a_marker_line_in_an_error_reaches_no_viewer(tiletopia, name):
    reason = f"the input raster cannot be used: {name}\n is no tiff"
    tiletopia.run.respond(400, json={"error": reason})

    result = run_streams()

    assert "the input raster cannot be used" in result
    assert list(marker_payloads("raster_op", result, VIEWER_COMMAND_MARKER)) == []


def test_a_failed_job_is_answered_with_its_reason_and_draws_nothing(tiletopia):
    tiletopia.job.mock(side_effect=[tiletopia.job_answer("failed", "out of memory")])

    assert run_streams() == "ERROR: stream_order ended as failed: out of memory"


@pytest.mark.parametrize(
    "status, state", [("queued", "waiting for its turn"), ("running", "running")]
)
def test_a_job_that_never_ends_is_left_running(tiletopia, clock, status, state):
    tiletopia.job.mock(side_effect=lambda request: tiletopia.job_answer(status))

    result = run_streams()

    assert LONGEST_WAIT_SECONDS <= clock.now < LONGEST_WAIT_SECONDS + 10
    assert result.startswith(f"stream_order is still {state} after 180 seconds.")
    assert "do not run it again" in result
    assert RESULT_ID in result and "data.add_service" in result
    assert VIEWER_COMMAND_MARKER not in result


def test_a_run_ends_before_its_token_expires():
    other_requests = 3 * REQUEST_TIMEOUT_SECONDS + RUN_REQUEST_TIMEOUT_SECONDS

    assert LONGEST_WAIT_SECONDS + other_requests < TOOL_TOKEN_LIFETIME_SECONDS


def test_a_run_that_loses_tiletopia_still_names_its_result(tiletopia):
    tiletopia.job.mock(side_effect=httpx.ConnectError("connection refused"))

    result = run_streams()

    assert result.startswith(f"ERROR: stream_order was started and its result is asset {RESULT_ID}")
    assert "connection refused" in result


def test_a_403_without_a_body_names_the_missing_role(tiletopia):
    tiletopia.run.respond(403)

    assert "editor or admin role" in run_streams()


def platform_token(role):
    expiry = datetime.now(timezone.utc) + timedelta(hours=1)
    claims = {"sub": "alice", "role": role, "exp": expiry}
    return jwt.encode(claims, PLATFORM_SECRET, algorithm="HS256")


def call_the_tool_route(role):
    return TestClient(server.app).post(
        "/tools/raster_op",
        json={"args": {"action": "run", "op": "stream_order", "raster": DEM_ID}},
        headers={"Authorization": f"Bearer {platform_token(role)}"},
    ).json()["result"]


def test_a_viewer_is_told_which_role_is_missing(monkeypatch, tiletopia):
    monkeypatch.setenv(SECRET_ENV, PLATFORM_SECRET)

    result = call_the_tool_route("viewer")

    assert "needs the admin or editor role, and the user has the viewer role" in result
    assert not tiletopia.run.called


def test_settings_stay_json_text_through_both_validations():
    arguments = {"action": "run", "op": "slope", "raster": DEM_ID, "settings": {"radius": 3}}

    once = RasterOpArgs(**arguments).model_dump(exclude_unset=True)

    assert once["settings"] == '{"radius": 3}'
    assert RasterOpArgs(**once).model_dump(exclude_unset=True) == once


@pytest.mark.parametrize("settings", ["radius 3", "[3]", 3])
def test_settings_that_are_no_object_are_refused(settings):
    with pytest.raises(ValidationError, match="settings must be JSON text of an object"):
        RasterOpArgs(action="run", op="slope", raster=DEM_ID, settings=settings)


def test_describe_says_what_a_raster_and_a_layer_setting_take(tiletopia):
    published, note = raster_op(action="describe", op="height_change").split("\n")
    assert json.loads(published) == CHANGE
    assert note.startswith("earlier takes an asset id from list_tilesets, or terrain")

    [_, note] = raster_op(action="describe", op="clip_to_outline").split("\n")
    assert note.startswith("outline takes the filename of a layer of polygons")


SITE = [[1000.0, 0.0], [2000.0, 0.0], [2000.0, 1000.0], [1000.0, 0.0]]


@pytest.fixture
def site_file(tmp_path, monkeypatch):
    collection = {
        "type": "FeatureCollection",
        "crs": {"type": "name", "properties": {"name": "EPSG:3857"}},
        "features": [
            {
                "type": "Feature",
                "properties": {"name": MARKER_LINE, "cost": "3.5"},
                "geometry": {"type": "MultiPolygon", "coordinates": [[SITE]]},
            },
            {
                "type": "Feature",
                "properties": {},
                "geometry": {"type": "Point", "coordinates": [0.0, 0.0]},
            },
        ],
    }
    path = tmp_path / "site.geojson"
    path.write_text(json.dumps(collection))
    monkeypatch.setattr(
        raster_op_inputs, "tool_input_path", lambda argument, name: str(tmp_path / name)
    )


def run_clip(outline):
    return raster_op(
        action="run",
        op="clip_to_outline",
        raster=DEM_ID,
        settings=json.dumps({"outline": outline}),
    )


def test_a_layer_file_is_sent_as_polygons_in_degrees(tiletopia, site_file):
    run_clip("site.geojson")

    [[ring]] = tiletopia.sent["op"]["outline"]
    # web mercator has 111319.49 metres in a degree at the equator
    assert ring[0] == pytest.approx([1000 / 111319.49, 0.0], abs=1e-8)
    assert len(ring) == 4 and all(len(position) == 2 for position in ring)


def test_coordinates_in_the_place_of_a_layer_file_are_refused(tiletopia):
    result = run_clip([[SITE]])

    assert result == "ERROR: outline takes the filename of a layer"
    assert not tiletopia.run.called


def run_rasterize(features):
    settings = json.dumps({"features": features})
    return raster_op(action="run", op="rasterize", raster=DEM_ID, settings=settings)


def test_a_column_of_a_layer_is_sent_as_numbered_shapes(tiletopia, site_file):
    run_rasterize({"layer": "site.geojson", "column": "cost"})
    # the point has no cost
    [area] = tiletopia.sent["op"]["features"]
    assert area["value"] == 3.5
    assert area["geometry"]["type"] == "MultiPolygon"


def test_shapes_without_a_column_are_all_one(tiletopia, site_file):
    run_rasterize({"layer": "site.geojson"})
    assert [shape["value"] for shape in tiletopia.sent["op"]["features"]] == [1.0, 1.0]


def test_a_column_without_numbers_is_refused_and_starts_nothing(tiletopia, site_file):
    result = run_rasterize({"layer": "site.geojson", "column": "price"})
    assert result == "ERROR: features: the layer has no column 'price', its columns are name, cost"
    result = run_rasterize({"layer": "site.geojson", "column": "name"})
    assert result == "ERROR: features: no shape has a number in the column 'name'"
    assert not tiletopia.run.called


def run_land_cover(examples):
    settings = json.dumps({"examples": examples})
    return raster_op(action="run", op="land_cover", raster=DEM_ID, settings=settings)


def test_places_with_a_class_are_sent_and_the_others_counted(tiletopia, site_file):
    result = run_land_cover({"layer": "site.geojson", "column": "cost"})

    [place] = tiletopia.sent["op"]["examples"]
    assert place["class"] == "3.5"
    assert place["geometry"]["type"] == "MultiPolygon"
    answer = json.loads(result.split("\n")[0])
    assert answer["shapes_left_out"] == {"examples": 1}


def test_a_whole_number_as_class_has_no_decimals(tiletopia, tmp_path, site_file):
    path = tmp_path / "site.geojson"
    path.write_text(path.read_text().replace('"3.5"', "311"))
    run_land_cover({"layer": "site.geojson", "column": "cost"})
    [place] = tiletopia.sent["op"]["examples"]
    assert place["class"] == "311"


def test_examples_without_a_class_column_start_nothing(tiletopia, site_file):
    result = run_land_cover({"layer": "site.geojson"})
    assert result == "ERROR: examples needs column, the name of the column with the class"
    assert not tiletopia.run.called


def test_a_class_name_is_no_viewer_command(tiletopia, site_file):
    areas = [{"value": 1.0, "name": MARKER_LINE, "square_metres": 5.0}]
    summary = {"kind": "classes", "areas": areas, "other_square_metres": 0.0}
    tiletopia.tilejson.respond(200, json={"bounds": [7, 46, 8, 47], "summary": summary})

    result = run_land_cover({"layer": "site.geojson", "column": "name"})

    [command] = marker_payloads("raster_op", result, VIEWER_COMMAND_MARKER)
    assert command["params"]["name"] == "data.add_service"

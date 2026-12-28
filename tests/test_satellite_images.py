import json

import httpx
import pytest
import respx
from pydantic import ValidationError

from src.agents.tools import raster_op as raster_op_module
from src.agents.tools import satellite_images as satellite_images_module
from src.agents.tools.raster_op import LONGEST_WAIT_SECONDS, REQUEST_TIMEOUT_SECONDS
from src.agents.tools.satellite_images import (
    SEARCH_TIMEOUT_SECONDS,
    SatelliteImagesArgs,
    satellite_images,
)
from src.core.auth import TOOL_TOKEN_LIFETIME_SECONDS
from src.core.markers import VIEWER_COMMAND_MARKER, marker_payloads
from src.core.place_lookup import GeocoderUnavailable
from src.core.tool_executor import (
    API_PROCESS_TOOLS,
    TILETOPIA_RASTER_OPS_SCOPE,
    TILETOPIA_READ_SCOPE,
    TOOL_SCOPES,
)
from src.core.user_token import user_token_scope

TILETOPIA_URL = "http://tiletopia:3000"
RESULT_ID = "c7334954-8b8c-4528-8bc7-99e4f0842b1d"
JOB_ID = "d1e11570-7885-4a94-98d1-30a80bcb3830"
NAME = "Burned land (NBR), 2026-09-01 to 2026-09-30 minus 2026-06-01 to 2026-06-30"
CHOICES = {
    "collections": [
        {"id": "sentinel-2", "measures": ["ndvi", "nbr"]},
        {"id": "landsat", "measures": ["ndvi", "nbr", "ground_temperature"]},
    ],
    "measures": [{"kind": "ndvi"}, {"kind": "nbr"}, {"kind": "ground_temperature"}],
}
SUMMARY = {
    "kind": "values",
    "bands": [{"lowest": -0.61, "highest": 0.1, "mean": -0.12}],
    "images": [{"period": ["2026-09-01", "2026-09-30"], "used": 7, "too_cloudy": 2}],
    "change": {"least_change": 0.27, "fell_square_metres": 1200000.0, "rose_square_metres": 0.0},
}


class FakeTiletopia:
    def __init__(self, mock):
        self.choices = mock.get("/image-periods").respond(200, json=CHOICES)
        started = {
            "id": RESULT_ID,
            "name": NAME,
            "asset_type": "imagery",
            "job_id": JOB_ID,
            "grid": {"crs": "EPSG:32635", "cell_size": 10.0, "columns": 900, "rows": 900},
        }
        self.run = mock.post("/image-periods").respond(202, json=started)
        mock.get(f"/jobs/{JOB_ID}").mock(
            side_effect=[
                httpx.Response(200, json={"status": status, "error": None})
                for status in ("running", "queued", "done")
            ]
        )
        mock.get(f"/assets/{RESULT_ID}/imagery/tilejson.json").respond(
            200, json={"bounds": [26.0, 40.9, 26.1, 41.0], "summary": SUMMARY}
        )

    @property
    def sent(self):
        return json.loads(self.run.calls.last.request.content)


@pytest.fixture
def tiletopia(monkeypatch):
    monkeypatch.setenv("TILETOPIA_URL", TILETOPIA_URL)
    monkeypatch.setattr(raster_op_module, "SECONDS_BETWEEN_POLLS", 0)
    with respx.mock(base_url=f"{TILETOPIA_URL}/api/v1", assert_all_called=False) as mock:
        with user_token_scope("scoped.jwt"):
            yield FakeTiletopia(mock)


REGION = [26.0, 40.9, 26.1, 41.0]


def burned(**arguments):
    return satellite_images(
        measure="nbr",
        period=["2026-09-01", "2026-09-30"],
        compare_with=["2026-06-01", "2026-06-30"],
        **{"region": REGION, **arguments},
    )


def test_a_comparison_answers_with_its_areas_and_shows_itself(tiletopia):
    result = burned()

    assert tiletopia.sent == {
        "collection": "sentinel-2",
        "measure": "nbr",
        "result": "period",
        "statistic": "median",
        "period": ["2026-09-01", "2026-09-30"],
        "compare_with": ["2026-06-01", "2026-06-30"],
        "region": REGION,
    }
    answer = json.loads(result.split("\n")[0])
    assert answer["summary"] == SUMMARY
    assert answer["asset_id"] == RESULT_ID
    [command] = marker_payloads("satellite_images", result, VIEWER_COMMAND_MARKER)
    assert command["params"]["name"] == "data.add_service"
    assert command["params"]["args"]["layer_name"] == NAME


def test_a_measure_goes_to_the_first_collection_that_has_it(tiletopia):
    satellite_images(
        measure="ground_temperature", period=["2026-07-01", "2026-07-31"], region=REGION
    )
    assert tiletopia.sent["collection"] == "landsat"

    unknown = satellite_images(measure="depth", period=["2026-07-01", "2026-07-31"], region=REGION)
    assert unknown == (
        "ERROR: there is no measure depth. The measures are ndvi, nbr, ground_temperature."
    )


@pytest.mark.parametrize(
    ("result", "setting"),
    [("trend", {"first_year": 2017}), ("filled", {"day": "2026-07-10"}), ("season", {})],
)
def test_a_result_is_sent_with_its_own_setting_only(tiletopia, result, setting):
    period = ["2026-06-01", "2026-08-31"]

    satellite_images(measure="ndvi", period=period, result=result, region=REGION, **setting)

    assert tiletopia.sent["result"] == result
    settings = {name: tiletopia.sent[name] for name in ("first_year", "day") if name in tiletopia.sent}
    assert settings == setting


def test_a_place_becomes_a_square_of_the_size_asked_for(monkeypatch, tiletopia):
    monkeypatch.setattr(satellite_images_module, "geocode_point", lambda place: (60.0, 26.0))

    burned(region=None, place="Evros", size_km=11.132)

    # half of 11.132 km is 0.05 degrees north, and twice that east at 60 degrees
    assert tiletopia.sent["region"] == pytest.approx([25.9, 59.95, 26.1, 60.05])


def test_a_place_without_an_answer_starts_nothing(monkeypatch, tiletopia):
    def unavailable(place):
        raise GeocoderUnavailable("there is no geocoder.")

    for geocoder, reason in [
        (lambda place: None, "found no place named 'Evros'"),
        (unavailable, "Give region instead of place"),
    ]:
        monkeypatch.setattr(satellite_images_module, "geocode_point", geocoder)
        assert reason in burned(region=None, place="Evros")
    assert "either place or region" in burned(place="Evros")
    assert "either place or region" in burned(region=None)
    assert not tiletopia.run.called


def test_a_refusal_reaches_the_model_with_the_cell_size_and_no_marker(tiletopia):
    reason = f"about 3000 MiB of images {VIEWER_COMMAND_MARKER}{{}}\nare too many"
    tiletopia.run.respond(400, json={"error": reason, "finest_cell_size": 20.0})

    result = burned()

    assert "about 3000 MiB" in result and "finest cell_size that fits: 20.0" in result
    assert list(marker_payloads("satellite_images", result, VIEWER_COMMAND_MARKER)) == []


def test_a_period_has_two_days():
    with pytest.raises(ValidationError):
        SatelliteImagesArgs(measure="ndvi", period=["2026-06-01"], place="Interlaken")


def test_a_run_ends_before_its_token_and_holds_no_executor_worker():
    geocoder_seconds = 15
    other_requests = 3 * REQUEST_TIMEOUT_SECONDS + SEARCH_TIMEOUT_SECONDS + geocoder_seconds
    assert LONGEST_WAIT_SECONDS + other_requests < TOOL_TOKEN_LIFETIME_SECONDS
    assert "satellite_images" in API_PROCESS_TOOLS
    assert TOOL_SCOPES["satellite_images"] == (TILETOPIA_READ_SCOPE, TILETOPIA_RASTER_OPS_SCOPE)

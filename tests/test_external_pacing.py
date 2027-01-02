import json
import multiprocessing
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import osmnx
import pytest
import requests
from osmnx._errors import ResponseStatusCodeError
from shapely.geometry import box

from src.agents.tools._osm_features import osm_features_inside
from src.core import external_pacing, place_lookup, utils
from src.core.external_pacing import (
    SECONDS_BETWEEN_REQUESTS,
    OverpassQueryFailed,
    PacedRequests,
    wait_for_turn,
)
from src.core.place_lookup import OVERPASS_URL

CALLERS = 3
START_WAIT_SECONDS = 60


@pytest.fixture
def pacing_directory(tmp_path, monkeypatch):
    monkeypatch.setattr(external_pacing, "PACING_DIRECTORY", tmp_path)
    return tmp_path


def take_turn_in_another_process(pacing_directory, ready, start, finished_at):
    external_pacing.PACING_DIRECTORY = pacing_directory
    ready.set()
    start.wait(START_WAIT_SECONDS)
    wait_for_turn(OVERPASS_URL)
    finished_at.value = time.time()


def test_calls_from_two_processes_are_spaced_apart(pacing_directory):
    context = multiprocessing.get_context("spawn")
    ready = context.Event()
    start = context.Event()
    finished_at = context.Value("d", 0.0)
    other = context.Process(
        target=take_turn_in_another_process,
        args=(pacing_directory, ready, start, finished_at),
    )
    other.start()
    assert ready.wait(START_WAIT_SECONDS)

    started_at = time.time()
    start.set()
    wait_for_turn(OVERPASS_URL)
    ours_finished_at = time.time()
    other.join(START_WAIT_SECONDS)

    assert other.exitcode == 0
    later = max(ours_finished_at, finished_at.value)
    assert later - started_at >= SECONDS_BETWEEN_REQUESTS


def test_calls_from_threads_line_up_one_interval_apart(pacing_directory):
    started_at = time.time()
    callers = [
        threading.Thread(target=wait_for_turn, args=(OVERPASS_URL,))
        for _ in range(CALLERS)
    ]
    for caller in callers:
        caller.start()
    for caller in callers:
        caller.join()

    assert time.time() - started_at >= (CALLERS - 1) * SECONDS_BETWEEN_REQUESTS


def test_osmnx_requests_wait_their_turn_once_the_geo_stack_is_loaded(
    pacing_directory, monkeypatch
):
    monkeypatch.setattr(osmnx.settings, "requests_kwargs", {})

    utils.preload_geo_stack()
    paced = osmnx.settings.requests_kwargs["auth"]
    request = requests.Request("GET", OVERPASS_URL).prepare()
    started_at = time.time()
    paced(request)
    paced(request)

    assert isinstance(paced, PacedRequests)
    assert time.time() - started_at >= SECONDS_BETWEEN_REQUESTS


TIMED_OUT = {
    "elements": [],
    "remark": 'runtime error: Query timed out in "query" at line 1 after 31 seconds.',
}


@pytest.fixture
def overpass_answering(pacing_directory, monkeypatch):
    servers = []

    def start(answer, refusals=0, dropped_connections=0):
        requests_seen = []

        class Overpass(BaseHTTPRequestHandler):
            def do_POST(self):
                requests_seen.append(
                    self.rfile.read(int(self.headers["Content-Length"]))
                )
                if len(requests_seen) <= dropped_connections:
                    self.close_connection = True
                    return
                refused = len(requests_seen) <= refusals
                body = b"at capacity" if refused else json.dumps(answer).encode()
                self.send_response(502 if refused else 200)
                self.send_header(
                    "Content-Type", "text/plain" if refused else "application/json"
                )
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        server = HTTPServer(("127.0.0.1", 0), Overpass)
        servers.append(server)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        monkeypatch.setattr(osmnx.settings, "requests_kwargs", {})
        monkeypatch.setattr(osmnx.settings, "use_cache", False)
        monkeypatch.setattr(osmnx.settings, "overpass_rate_limit", False)
        monkeypatch.setattr(
            osmnx.settings, "overpass_url", f"http://127.0.0.1:{server.server_port}/api"
        )
        monkeypatch.setattr(place_lookup, "OVERPASS_URL", osmnx.settings.overpass_url)
        utils.preload_geo_stack()
        return requests_seen

    yield start
    for server in servers:
        server.shutdown()
        server.server_close()


def test_an_overpass_timeout_is_not_an_area_without_features(overpass_answering):
    overpass_answering(TIMED_OUT)

    with pytest.raises(OverpassQueryFailed, match="Query timed out"):
        osm_features_inside(box(7.41, 43.73, 7.42, 43.74), {"amenity": "cafe"})


def test_an_area_without_features_is_empty(overpass_answering):
    overpass_answering({"elements": []})

    assert osm_features_inside(box(7.41, 43.73, 7.42, 43.74), {"amenity": "cafe"}).empty


CAFE = {"elements": [{"type": "node", "id": 1, "lat": 43.735, "lon": 7.415, "tags": {"amenity": "cafe"}}]}


@pytest.mark.parametrize(("refusals", "answers"), [(2, True), (3, False)])
def test_a_query_is_sent_again_while_overpass_is_at_capacity(
    overpass_answering, monkeypatch, refusals, answers
):
    monkeypatch.setattr(external_pacing, "OVERPASS_AT_CAPACITY_WAITS_SECONDS", (0, 0))
    requests_seen = overpass_answering(CAFE, refusals=refusals)
    area = box(7.41, 43.73, 7.42, 43.74)

    if answers:
        assert len(osm_features_inside(area, {"amenity": "cafe"})) == 1
    else:
        with pytest.raises(ResponseStatusCodeError, match="502"):
            osm_features_inside(area, {"amenity": "cafe"})

    assert len(requests_seen) == 3
    assert len(set(requests_seen)) == 1


@pytest.mark.parametrize("trouble", ["refusals", "dropped_connections"])
def test_an_outline_is_asked_for_again_while_overpass_is_busy(
    overpass_answering, monkeypatch, trouble
):
    monkeypatch.setattr(external_pacing, "OVERPASS_AT_CAPACITY_WAITS_SECONDS", (0, 0))
    requests_seen = overpass_answering(CAFE, **{trouble: 2})

    assert place_lookup.osm_geometry("node", 1).coords[0] == (7.415, 43.735)
    assert len(requests_seen) == 3


def test_an_outline_fails_once_overpass_has_dropped_every_connection(
    overpass_answering, monkeypatch
):
    monkeypatch.setattr(external_pacing, "OVERPASS_AT_CAPACITY_WAITS_SECONDS", (0, 0))
    requests_seen = overpass_answering(CAFE, dropped_connections=3)

    with pytest.raises(requests.ConnectionError):
        place_lookup.osm_geometry("node", 1)
    assert len(requests_seen) == 3

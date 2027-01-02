from __future__ import annotations

import fcntl
import re
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit

import requests

# overpass answers 429 to an address that sends queries too quickly
SECONDS_BETWEEN_REQUESTS = 1.1
# every tool run is its own process, so the turn is kept in a file they all lock
PACING_DIRECTORY = Path(tempfile.gettempdir()) / "geolang-external-pacing"
UNSAFE_HOST_CHARACTERS = re.compile(r"[^A-Za-z0-9.-]")


def wait_for_turn(url: str) -> None:
    host = UNSAFE_HOST_CHARACTERS.sub("_", urlsplit(url).hostname or "")
    PACING_DIRECTORY.mkdir(exist_ok=True)
    turn_file = PACING_DIRECTORY / host
    turn_file.touch()
    with open(turn_file, "r+") as last_request:
        # held until the file closes, so waiting callers line up behind this one
        fcntl.flock(last_request, fcntl.LOCK_EX)
        recorded = last_request.read().strip()
        last_request_at = float(recorded) if recorded else 0.0
        wait = min(
            SECONDS_BETWEEN_REQUESTS,
            last_request_at + SECONDS_BETWEEN_REQUESTS - time.time(),
        )
        if wait > 0:
            time.sleep(wait)
        last_request.seek(0)
        last_request.truncate()
        last_request.write(str(time.time()))


class PacedRequests(requests.auth.AuthBase):
    def __call__(self, request: requests.PreparedRequest) -> requests.PreparedRequest:
        wait_for_turn(request.url)
        return request


class OverpassQueryFailed(RuntimeError):
    pass


def refuse_unfinished_answer(answer: dict) -> None:
    # overpass answers 200 to a query that ran out of time or memory, with part of the elements or none
    remark = answer.get("remark", "")
    if remark.startswith("runtime error"):
        raise OverpassQueryFailed(f"Overpass did not finish the query: {remark}")


# overpass answers 502 when it is at capacity and asks callers to double the wait each time
OVERPASS_AT_CAPACITY_STATUS = 502
OVERPASS_AT_CAPACITY_WAITS_SECONDS = (5, 10, 20, 40)


def retry_while_at_capacity(
    response: requests.Response, **request_arguments
) -> requests.Response:
    for wait in OVERPASS_AT_CAPACITY_WAITS_SECONDS:
        if response.status_code != OVERPASS_AT_CAPACITY_STATUS:
            break
        response.close()
        time.sleep(wait)
        wait_for_turn(response.request.url)
        response = response.connection.send(response.request, **request_arguments)
    return response


def send_while_connections_fail(send):
    for wait in OVERPASS_AT_CAPACITY_WAITS_SECONDS:
        try:
            return send()
        except requests.ConnectionError:
            time.sleep(wait)
    return send()


def check_overpass_response(response: requests.Response, **_request_arguments) -> None:
    # the overpass status page and its 429 and 504 pages are not json
    if "json" in response.headers.get("Content-Type", ""):
        refuse_unfinished_answer(response.json())


# osmnx sends every overpass request with these keyword arguments
def pace_osmnx_requests() -> None:
    import osmnx

    # osmnx asks overpass for a free slot before each query, and that can take a minute
    osmnx.settings.overpass_rate_limit = False
    osmnx.settings.requests_kwargs = {
        **osmnx.settings.requests_kwargs,
        "auth": PacedRequests(),
        "hooks": {"response": [retry_while_at_capacity, check_overpass_response]},
    }

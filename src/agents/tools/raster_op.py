import json
import re
import time
from typing import Literal, Optional

import httpx
from pydantic import BaseModel, Field, field_validator

from src.core.markers import VIEWER_COMMAND_MARKER
from src.core.user_token import service_headers

from ._raster_op_inputs import input_notes, settings_with_layers, shapes_left_out
from ._tiletopia import tiletopia_url

PLATFORM_TERRAIN = "terrain"


class RasterOpArgs(BaseModel):
    action: Literal["list", "describe", "run"]
    op: Optional[str] = Field(
        None, description="An op's name from action list. Needed by describe and run."
    )
    raster: Optional[str] = Field(
        None,
        description=(
            "Needed by run: the id of an imagery or terrain asset from list_tilesets, or "
            "the word terrain for the platform's elevation data."
        ),
    )
    # models leave a bare object schema with no properties empty
    settings: Optional[str] = Field(
        None,
        description=(
            "The op's settings as JSON text of an object, with the names and units that "
            "describe gives, e.g. '{\"threshold\": 50000}'. A place is [longitude, latitude]."
        ),
    )
    region: Optional[list[float]] = Field(
        None,
        min_length=4,
        max_length=4,
        description=(
            "The area to compute as west, south, east, north in degrees. Needed when raster "
            "is terrain. Left out, the whole asset is computed."
        ),
    )
    cell_size: Optional[float] = Field(
        None, description="Metres. Left out, the raster's own cell size is used."
    )
    metres_per_height_unit: Optional[float] = Field(
        None, description="Only for an asset with heights not in metres: 0.3048 for feet."
    )

    @field_validator("settings", mode="before")
    @classmethod
    def keep_settings_as_json_text_of_an_object(cls, value):
        if value is None:
            return None
        if isinstance(value, dict):
            return json.dumps(value)
        try:
            is_object = isinstance(json.loads(value), dict)
        except (TypeError, json.JSONDecodeError):
            is_object = False
        if not is_object:
            raise ValueError("settings must be JSON text of an object")
        return value


class RasterOpFailed(Exception):
    pass


REQUEST_TIMEOUT_SECONDS = 15
# tiletopia downloads missing height files for up to 30 seconds before it answers a run
RUN_REQUEST_TIMEOUT_SECONDS = 45


def tiletopia_answer(
    method: str,
    route: str,
    body: dict | None = None,
    timeout: float = REQUEST_TIMEOUT_SECONDS,
) -> dict:
    try:
        response = httpx.request(
            method,
            f"{tiletopia_url()}/api/v1{route}",
            json=body,
            headers=service_headers(),
            timeout=timeout,
        )
    except httpx.HTTPError as error:
        raise RasterOpFailed(f"tiletopia was not reached: {error}") from error
    if response.is_success:
        return response.json()
    if response.status_code == 403:
        raise RasterOpFailed(
            "raster ops need the editor or admin role, and this user has neither. "
            "Tell the user that an admin can change the role."
        )
    if response.headers.get("content-type") != "application/json":
        raise RasterOpFailed(f"tiletopia answered {response.status_code}")
    refusal = response.json()
    reason = f"tiletopia answered {response.status_code}: {refusal['error']}"
    if "finest_cell_size" in refusal:
        reason += f" (finest cell_size that fits: {refusal['finest_cell_size']})"
    raise RasterOpFailed(reason)


def _published_ops() -> list[dict]:
    return tiletopia_answer("GET", "/raster-ops")["ops"]


def _published_op(kind: str) -> dict:
    ops = {op["kind"]: op for op in _published_ops()}
    if kind not in ops:
        raise RasterOpFailed(f"there is no raster op {kind}. The ops are {', '.join(ops)}.")
    return ops[kind]


def _list_ops() -> str:
    lines = [
        f"{op['kind']}: {op['title']}, reads {op['x-input']}. {op['description']}"
        for op in _published_ops()
    ]
    return "\n".join([*lines, "Call describe for an op's settings before run."])


# tool tokens expire after 300 seconds, and the other requests of a run can take 90
LONGEST_WAIT_SECONDS = 180
SECONDS_BETWEEN_POLLS = 2
UNFINISHED_JOB_STATES = {"queued": "waiting for its turn", "running": "running"}


def _job_after_waiting(job_id: str) -> dict:
    deadline = time.monotonic() + LONGEST_WAIT_SECONDS
    while True:
        job = tiletopia_answer("GET", f"/jobs/{job_id}")
        if job["status"] not in UNFINISHED_JOB_STATES or time.monotonic() >= deadline:
            return job
        time.sleep(SECONDS_BETWEEN_POLLS)


def _result_numbers(asset_id: str, asset_type: str) -> dict:
    if asset_type == "imagery":
        tilejson = tiletopia_answer("GET", f"/assets/{asset_id}/imagery/tilejson.json")
        return {"summary": tilejson["summary"], "bounds": tilejson["bounds"]}
    summary = tiletopia_answer("GET", f"/assets/{asset_id}/documents/summary.json")
    return {"summary": summary}


def _viewer_action(asset_id: str, asset_type: str, layer_name: str) -> dict:
    # viewtopia's nginx rewrites /tiles/ to tiletopia's /api/ on the viewer's origin
    asset_url = f"/tiles/v1/assets/{asset_id}"
    if asset_type == "imagery":
        url = f"{asset_url}/imagery/{{z}}/{{x}}/{{y}}.png"
        arguments = {"type": "xyz", "url": url, "layer_name": layer_name}
        return {"name": "data.add_service", "args": arguments}
    url = f"{asset_url}/documents/doc.geojson"
    return {"name": "data.import_url", "args": {"url": url, "layer_name": layer_name}}


def _run_op(kind: str, raster: str, settings: str | None, options: dict) -> str:
    op = _published_op(kind)
    title = op["title"]
    try:
        given = json.loads(settings or "{}")
        filled = settings_with_layers(op, given)
        left_out = shapes_left_out(op, given, filled)
    except ValueError as error:
        raise RasterOpFailed(str(error)) from error
    body = {
        "input": PLATFORM_TERRAIN if raster == PLATFORM_TERRAIN else {"asset": raster},
        "op": {**filled, "kind": kind},
        **{name: value for name, value in options.items() if value is not None},
    }
    started = tiletopia_answer("POST", "/raster-ops", body, RUN_REQUEST_TIMEOUT_SECONDS)
    about = {"op": kind, "description": op["description"]}
    if left_out:
        about["shapes_left_out"] = left_out
    return result_of(started, kind, title, about)


def result_of(started: dict, label: str, title: str, about: dict) -> str:
    asset_id, asset_type = started["id"], started["asset_type"]
    try:
        job = _job_after_waiting(started["job_id"])
        is_done = job["status"] == "done"
        numbers = _result_numbers(asset_id, asset_type) if is_done else {}
    except RasterOpFailed as error:
        raise RasterOpFailed(
            f"{label} was started and its result is asset {asset_id}, but then {error}"
        ) from error

    shown_by = _viewer_action(asset_id, asset_type, title)
    if job["status"] in UNFINISHED_JOB_STATES:
        state = UNFINISHED_JOB_STATES[job["status"]]
        return (
            f"{label} is still {state} after {LONGEST_WAIT_SECONDS} seconds. It goes on without "
            f"this chat, so do not run it again. Tell the user that {title} is still {state} "
            "on the server and that the result will be in the Assets panel when it is done. "
            f"The result is asset {asset_id}. When the user asks for it and list_tilesets has "
            f"it as ready, call viewer_control with action run and {json.dumps(shown_by)}."
        )
    if not is_done:
        reason = f": {job['error']}" if job["error"] else ""
        raise RasterOpFailed(f"{label} ended as {job['status']}{reason}")

    # class names come from a user's file, and viewer markers start with two underscores
    numbers = json.loads(re.sub("_{2,}", "_", json.dumps(numbers)))
    answer = {
        "asset_id": asset_id,
        **about,
        **numbers,
        "grid": started["grid"],
        "note": (
            f"The viewer adds the result as the layer {title} by itself: do not add it again. "
            "bounds are west, south, east, north. grid.cell_size is in the units of grid.crs."
        ),
    }
    command = {"action": "run", "params": shown_by}
    return f"{json.dumps(answer)}\n{VIEWER_COMMAND_MARKER}{json.dumps(command)}"


def error_answer(error: RasterOpFailed) -> str:
    # tiletopia's error texts can include a file name, and viewer markers start with two underscores
    return "ERROR: " + re.sub("_{2,}", "_", str(error))


def raster_op(
    action: str,
    op: str = None,
    raster: str = None,
    settings: str = None,
    region: list[float] = None,
    cell_size: float = None,
    metres_per_height_unit: float = None,
) -> str:
    """
    Compute a new raster, lines or areas from the user's raster or from the platform's
    terrain: slope, contours, streams, watersheds, visible ground, flood depth, walking time,
    band math, buildings in an aerial photo and more. list names the ops, describe gives one op's settings, run computes it,
    adds the result to the map and answers with its numbers. Call describe before run. When
    a run is refused, fix what the refusal names: a larger cell_size or a smaller region.
    """
    if action != "list" and not op:
        return f"ERROR: action {action} needs op, a name from action list."
    if action == "run" and not raster:
        return "ERROR: action run needs raster, an asset id from list_tilesets or terrain."
    options = {
        "region": region,
        "cell_size": cell_size,
        "metres_per_height_unit": metres_per_height_unit,
    }
    try:
        if action == "list":
            return _list_ops()
        if action == "describe":
            published = _published_op(op)
            return json.dumps(published) + input_notes(published)
        return _run_op(op, raster, settings, options)
    except RasterOpFailed as error:
        return error_answer(error)


TOOL_FUNCTION = raster_op
TOOL_SCHEMA = RasterOpArgs

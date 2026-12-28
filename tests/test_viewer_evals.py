"""The viewer eval scorer: same tool calls in, same score out.

The shipped tasks are fixtures, so these tests also guard that every one of them
names an action the viewer's catalogue offers.
"""

import json
from pathlib import Path

import httpx
import pytest
import respx

from evals import viewer_runner
from evals.scoring import aggregate
from evals.viewer_replies import MAXIMUM_FOLLOW_UPS
from evals.viewer_runner import (
    capture_calls,
    replay_recording,
    resolve_and_score,
    viewer_skip_reason,
    write_recording,
)
from evals.viewer_scoring import (
    VIEWER_CONTROL_TOOL,
    ViewerTask,
    equivalent_identifiers,
    load_tasks,
    score_calls,
)

FIXTURE_DIR = Path(__file__).resolve().parent.parent / "evals" / "viewer"
TASKS_DIR = FIXTURE_DIR / "tasks"
SNAPSHOT = json.loads((FIXTURE_DIR / "snapshot.json").read_text())
CATALOGUE = json.loads((FIXTURE_DIR / "catalogue.json").read_text())
READS_RESULTS = json.loads((FIXTURE_DIR / "reads_results.json").read_text())

HIDE_PARCELS = ViewerTask(
    {
        "id": "hide-parcels",
        "prompt": "hide the parcels layer",
        "expect": {
            "action": "run",
            "name": "layers.set_visible",
            "args": {"layer": "Parcels", "visible": False},
        },
    }
)

FLY_TO_PARIS = ViewerTask(
    {
        "id": "fly-to-paris",
        "prompt": "fly to Paris",
        "expect": {
            "action": "run",
            "name": "camera.fly_to",
            "args": {"lon": 2.35, "lat": 48.85},
        },
        "tolerance": {"lon": 0.5, "lat": 0.5},
    }
)


def run_call(name, **args):
    return {"action": "run", "name": name, "args": args}


def _capture(prompt):
    return capture_calls(prompt, {"system_prompt": "a system prompt"}, CATALOGUE, READS_RESULTS)


# ── the checks a call earns ──────────────────────────────────────────────


def test_the_expected_call_scores_one():
    result = score_calls(
        HIDE_PARCELS,
        [run_call("layers.set_visible", layer="Parcels", visible=False)],
        SNAPSHOT,
    )

    assert result.score == 1.0
    assert result.failures == []
    # the action and its two arguments
    assert result.total == 3


def test_a_wrong_catalogue_name_fails_the_action_check():
    result = score_calls(
        HIDE_PARCELS,
        [run_call("layers.remove", layer="Parcels", visible=False)],
        SNAPSHOT,
    )

    assert [c.name for c in result.failures] == ["calls run layers.set_visible"]
    assert result.failures[0].detail == "called run layers.remove"
    # the arguments were still right, so this is partial credit
    assert result.passed == 2


def test_the_layer_id_from_the_snapshot_passes_as_well_as_the_name():
    result = score_calls(
        HIDE_PARCELS,
        [run_call("layers.set_visible", layer="lyr_parcels", visible=False)],
        SNAPSHOT,
    )

    assert result.score == 1.0


def test_a_layer_the_snapshot_does_not_name_that_way_fails():
    result = score_calls(
        HIDE_PARCELS,
        [run_call("layers.set_visible", layer="lyr_flood", visible=False)],
        SNAPSHOT,
    )

    assert [c.name for c in result.failures] == ["layer = Parcels"]


def test_arguments_sent_as_json_text_still_score():
    call = {
        "action": "run",
        "name": "layers.set_visible",
        "args": '{"layer": "Parcels", "visible": false}',
    }

    assert score_calls(HIDE_PARCELS, [call], SNAPSHOT).score == 1.0


def test_arguments_sent_as_plain_fields_score():
    call = {"action": "run", "name": "layers.set_visible", "layer": "Parcels", "visible": False}

    assert score_calls(HIDE_PARCELS, [call], SNAPSHOT).score == 1.0


def test_arguments_written_into_url_score():
    call = {"action": "run", "name": "layers.set_visible", "url": '{"layer": "Parcels", "visible": false}'}

    assert score_calls(HIDE_PARCELS, [call], SNAPSHOT).score == 1.0


def test_a_plain_url_field_is_the_url_parameter():
    by_id = {task.id: task for task in load_tasks(TASKS_DIR)}
    call = {
        "action": "run",
        "name": "data.add_tileset",
        "url": "https://tiles.example.org/riverside/tileset.json",
    }

    assert score_calls(by_id["load-a-3d-tileset"], [call], SNAPSHOT).score == 1.0


def test_a_string_that_is_not_an_object_leaves_the_arguments_empty():
    call = {"action": "run", "name": "layers.set_visible", "args": "Parcels"}

    result = score_calls(HIDE_PARCELS, [call], SNAPSHOT)

    assert [c.name for c in result.failures] == ["layer = Parcels", "visible = False"]


def test_a_boolean_the_wrong_way_round_fails_only_that_argument():
    result = score_calls(
        HIDE_PARCELS,
        [run_call("layers.set_visible", layer="Parcels", visible=True)],
        SNAPSHOT,
    )

    assert [c.name for c in result.failures] == ["visible = False"]
    assert result.failures[0].detail == "got True"


def test_no_viewer_control_call_scores_zero():
    result = score_calls(HIDE_PARCELS, [], SNAPSHOT)

    assert result.score == 0.0
    assert result.failures[0].detail == "no viewer_control call"


def test_the_best_matching_call_is_the_one_scored():
    """A model that looked around first and then got it right has answered."""
    result = score_calls(
        HIDE_PARCELS,
        [
            run_call("project.list"),
            run_call("layers.set_visible", layer="Parcels", visible=False),
        ],
        SNAPSHOT,
    )

    assert result.score == 1.0


def test_scoring_is_deterministic():
    calls = [run_call("layers.set_visible", layer="lyr_parcels", visible=False)]
    first = score_calls(HIDE_PARCELS, calls, SNAPSHOT)
    second = score_calls(HIDE_PARCELS, calls, SNAPSHOT)

    assert [c.as_dict() for c in first.checks] == [c.as_dict() for c in second.checks]


# ── a fixed action is not an answer ──────────────────────────────────────


def test_a_fixed_action_call_does_not_answer_a_run_task():
    """The miss the catalogue exists to prevent: the old name, the right place."""
    result = score_calls(
        FLY_TO_PARIS, [{"action": "fly_to", "lon": 2.3522, "lat": 48.8566}], SNAPSHOT
    )

    assert [c.name for c in result.failures] == ["calls run camera.fly_to"]


def test_a_run_outside_its_tolerance_fails_that_argument():
    result = score_calls(
        FLY_TO_PARIS, [run_call("camera.fly_to", lon=4.9, lat=48.8566)], SNAPSHOT
    )

    assert [c.name for c in result.failures] == ["lon = 2.35"]


# ── a task asked from a different viewer state ───────────────────────────


def test_a_task_snapshot_replaces_top_level_fields_of_the_shared_one():
    task = ViewerTask(
        {
            "id": "change-to-3d",
            "prompt": "change to 3d",
            "expect": {"action": "run", "name": "view.set_tab", "args": {"tab": "globe"}},
            "snapshot": {"tab": "map"},
        }
    )

    asked_from = task.snapshot_for(SNAPSHOT)

    assert asked_from["tab"] == "map"
    assert asked_from["layers"] == SNAPSHOT["layers"]
    assert HIDE_PARCELS.snapshot_for(SNAPSHOT) == SNAPSHOT


def test_the_tab_tasks_are_asked_from_the_map_tab():
    by_id = {task.id: task for task in load_tasks(TASKS_DIR)}

    for task_id in ("change-to-3d", "renderer-back-to-the-globe"):
        assert by_id[task_id].snapshot == {"tab": "map"}, task_id


def test_returning_to_live_is_asked_from_a_past_moment():
    by_id = {task.id: task for task in load_tasks(TASKS_DIR)}

    asked_from = by_id["history-show-live"].snapshot_for(SNAPSHOT)

    assert asked_from["historyAt"] is not None
    assert asked_from["live"] == SNAPSHOT["live"]


# ── the snapshot's own names ─────────────────────────────────────────────


def test_the_snapshot_pairs_every_id_with_its_name():
    groups = equivalent_identifiers(SNAPSHOT)

    assert {"lyr_sensors", "sensors"} in groups
    assert {"lyr_buildings", "buildings"} in groups
    assert {"prj_riverside", "riverside widening"} in groups
    assert {"doc_riverside", "riverside live"} in groups


# ── the shipped suite ────────────────────────────────────────────────────


def test_every_task_names_an_action_the_viewer_offers():
    tasks = load_tasks(TASKS_DIR)
    catalogue_names = {entry["name"] for entry in CATALOGUE}

    assert len(tasks) == 104
    assert all(t.prompt and t.notes for t in tasks)
    for task in tasks:
        if task.tool != VIEWER_CONTROL_TOOL:
            continue
        assert task.action == "run", task.id
        assert task.name in catalogue_names, task.id


def test_the_suite_covers_every_action_in_the_catalogue():
    tasks = load_tasks(TASKS_DIR)
    covered = {t.name for t in tasks if t.tool == VIEWER_CONTROL_TOOL}

    assert covered == {entry["name"] for entry in CATALOGUE}


def test_every_task_asking_about_eval_duplex_has_it_uploaded():
    tasks = load_tasks(TASKS_DIR)

    asking = {t.id for t in tasks if "eval-duplex.ifc" in t.prompt}
    uploading = {t.id for t in tasks if t.needs_eval_duplex}

    assert asking
    assert uploading == asking


def test_eval_duplex_holds_the_ids_the_tasks_expect():
    fixture = (FIXTURE_DIR / "eval-duplex.ifc").read_text()
    by_id = {task.id: task for task in load_tasks(TASKS_DIR)}

    for task_id in ("count-fire-doors-on-level-3", "isolate-the-doors"):
        for global_id in by_id[task_id].args["ids"]:
            assert f"IFCDOOR('{global_id}'" in fixture, global_id


def test_a_task_must_expect_an_action():
    with pytest.raises(ValueError):
        ViewerTask({"id": "empty", "prompt": "do nothing"})


def test_a_run_task_must_name_the_action_it_runs():
    with pytest.raises(ValueError):
        ViewerTask({"id": "nameless", "prompt": "do it", "expect": {"action": "run"}})


def test_a_perfect_answer_to_every_task_aggregates_to_one():
    """A task nobody could satisfy is a broken task."""
    tasks = load_tasks(TASKS_DIR)
    results = []
    for task in tasks:
        if task.tool == VIEWER_CONTROL_TOOL:
            call = {"action": "run", "name": task.name, "args": dict(task.args)}
        else:
            call = {"action": task.action, **task.args}
        results.append(score_calls(task, [call], SNAPSHOT))

    assert aggregate(results)["score"] == 1.0
    assert aggregate(results)["perfect"] == len(tasks)


# ── reading the calls out of a run ───────────────────────────────────────


def _ndjson(*events):
    return "".join(json.dumps(e) + "\n" for e in events).encode()


def test_only_viewer_control_calls_are_captured():
    body = _ndjson(
        {"kind": "tool_call", "name": "list_outputs", "args": "{}"},
        {
            "kind": "tool_call",
            "name": "viewer_control",
            "args": json.dumps(
                {
                    "action": "run",
                    "name": "layers.set_visible",
                    "args": {"layer": "Parcels", "visible": False},
                }
            ),
        },
        {"kind": "text", "content": "hidden"},
        {"kind": "done"},
    )
    with respx.mock(base_url=viewer_runner.runner.SIBYL) as sibyl:
        route = sibyl.post("/runs").respond(200, content=body)
        calls = _capture("hide the parcels layer")

    assert score_calls(HIDE_PARCELS, calls, SNAPSHOT).score == 1.0
    sent = json.loads(route.calls.last.request.content)
    assert sent == {"system_prompt": "a system prompt", "message": "hide the parcels layer"}
    # a change is not answered, so the prompt was the only message
    assert len(route.calls) == 1


def test_a_task_naming_another_tool_scores_that_tools_calls():
    by_id = {task.id: task for task in load_tasks(TASKS_DIR)}
    task = by_id["total-wall-length-per-storey"]
    arguments = {
        "asset_id": "tower",
        "action": "aggregate",
        "group_by": "@storey",
        "property_keys": ["Qto_WallBaseQuantities.Length"],
    }
    body = _ndjson(
        {"kind": "tool_call", "name": "viewer_control", "args": '{"action": "run"}'},
        {"kind": "tool_call", "name": "query_elements", "args": json.dumps(arguments)},
        {"kind": "done"},
    )
    with respx.mock(base_url=viewer_runner.runner.SIBYL) as sibyl:
        sibyl.post("/runs").respond(200, content=body)
        calls = capture_calls(
            task.prompt,
            {"system_prompt": "a system prompt"},
            CATALOGUE,
            READS_RESULTS,
            tool=task.tool,
        )

    assert calls == [arguments]
    assert score_calls(task, calls, SNAPSHOT).score == 1.0


def test_a_raster_op_run_scores_the_settings_it_carries_as_json_text():
    task = {task.id: task for task in load_tasks(TASKS_DIR)}["streams-on-my-dem"]

    def score(op, settings):
        call = {**task.args, "action": "run", "op": op, "settings": json.dumps(settings)}
        return score_calls(task, [call], SNAPSHOT)

    right = {"threshold": 50000, "depressions": "breach"}
    assert score("stream_order", right).score == 1.0
    assert [check.name for check in score("stream_order", {"threshold": 5}).failures] == [
        "threshold = 50000.0"
    ]
    assert [check.name for check in score("watershed", right).failures] == ["op = stream_order"]


def test_a_raster_op_run_is_not_answered_as_a_viewer_action():
    arguments = {"action": "run", "op": "slope", "raster": "terrain"}
    body = _ndjson(
        {"kind": "tool_call", "name": "raster_op", "args": json.dumps(arguments)},
        {"kind": "done"},
    )
    with respx.mock(base_url=viewer_runner.runner.SIBYL) as sibyl:
        route = sibyl.post("/runs").respond(200, content=body)
        calls = capture_calls(
            "slope here", {"system_prompt": ""}, CATALOGUE, READS_RESULTS, tool="raster_op"
        )

    assert calls == [arguments]
    assert len(route.calls) == 1


def test_a_task_naming_another_tool_reports_that_tool_as_missing():
    by_id = {task.id: task for task in load_tasks(TASKS_DIR)}

    result = score_calls(by_id["total-wall-length-per-storey"], [], SNAPSHOT)

    assert result.score == 0.0
    assert result.failures[0].detail == "no query_elements call"


def test_a_task_for_a_tool_with_no_action_argument_scores_its_arguments():
    by_id = {task.id: task for task in load_tasks(TASKS_DIR)}
    task = by_id["compare-two-layer-files"]

    missing = score_calls(task, [], SNAPSHOT)
    wrong_file = score_calls(
        task, [{"layer_a_path": "walk_15.gpkg", "layer_b_path": "drive_30.gpkg"}], SNAPSHOT
    )

    assert score_calls(task, [dict(task.args)], SNAPSHOT).score == 1.0
    assert missing.failures[0].name == "calls compare_layers"
    assert [check.name for check in wrong_file.failures] == ["layer_b_path = walk_30.gpkg"]


def test_a_call_whose_arguments_will_not_parse_is_dropped():
    body = _ndjson(
        {"kind": "tool_call", "name": "viewer_control", "args": "not json"},
        {"kind": "done"},
    )
    with respx.mock(base_url=viewer_runner.runner.SIBYL) as sibyl:
        sibyl.post("/runs").respond(200, content=body)
        assert _capture("hide the parcels layer") == []


# ── the replies the viewer sends back ────────────────────────────────────


def _turn(*calls):
    events = [
        {"kind": "tool_call", "name": "viewer_control", "args": json.dumps(call)}
        for call in calls
    ]
    return httpx.Response(200, content=_ndjson(*events, {"kind": "done"}))


def _messages(route):
    return [json.loads(call.request.content)["message"] for call in route.calls]


def test_a_read_result_goes_back_and_the_next_call_is_captured_too():
    """The find-then-fly pair the viewer has and the harness used to lose."""
    with respx.mock(base_url=viewer_runner.runner.SIBYL) as sibyl:
        route = sibyl.post("/runs").mock(
            side_effect=[
                _turn(run_call("find_feature", query="old brewery")),
                _turn(run_call("camera.fly_to", lon=-0.1284, lat=51.5061)),
            ]
        )
        calls = _capture("fly to the old brewery")

    assert [c["name"] for c in calls] == ["find_feature", "camera.fly_to"]
    assert _messages(route)[1].startswith("Result of find_feature: ")


def test_a_refused_call_goes_back_as_the_failure_the_viewer_reports():
    with respx.mock(base_url=viewer_runner.runner.SIBYL) as sibyl:
        route = sibyl.post("/runs").mock(
            side_effect=[
                _turn(run_call("find_feature")),
                _turn(run_call("find_feature", query="Kingsway substation")),
                _turn(),
            ]
        )
        calls = _capture("where is the Kingsway substation?")

    assert len(calls) == 2
    assert _messages(route)[1] == (
        "find_feature failed: find_feature: query is required"
    )
    assert _messages(route)[2].startswith("Result of find_feature: ")


def test_the_reply_loop_stops_after_two_follow_ups():
    """A read whose answer draws another read must not run the model forever."""
    reading = run_call("dataset.list")
    with respx.mock(base_url=viewer_runner.runner.SIBYL) as sibyl:
        route = sibyl.post("/runs").mock(side_effect=lambda request: _turn(reading))
        calls = _capture("which datasets have versions I can look at?")

    assert len(route.calls) == 1 + MAXIMUM_FOLLOW_UPS
    assert len(calls) == 1 + MAXIMUM_FOLLOW_UPS


def test_a_turn_that_only_changed_the_viewer_ends_the_run():
    with respx.mock(base_url=viewer_runner.runner.SIBYL) as sibyl:
        route = sibyl.post("/runs").mock(
            side_effect=[
                _turn(run_call("find_feature", query="Kingsway substation")),
                _turn(run_call("layers.set_color", layer="Parcels", color="#ff8800")),
            ]
        )
        _capture("colour the parcel around the Kingsway substation")

    assert len(route.calls) == 2


# ── when the eval can run at all ─────────────────────────────────────────


def _stack(sibyl_up=True, profile="local"):
    mock = respx.mock(assert_all_called=False)
    mock.get(f"{viewer_runner.runner.GEOLANG}/tools").respond(200, json={"tools": []})
    if sibyl_up:
        mock.get(f"{viewer_runner.runner.SIBYL}/health").respond(200, json={"status": "ok"})
    else:
        mock.get(f"{viewer_runner.runner.SIBYL}/health").respond(503)
    mock.get(f"{viewer_runner.runner.SIBYL}/models").respond(
        200,
        json={
            "active": f"{profile}:some-model",
            "profiles": [
                {
                    "id": f"{profile}:some-model",
                    "model": "some-model",
                    "server": profile,
                }
            ],
        },
    )
    return mock


def test_a_ready_local_stack_is_not_skipped_without_geodukt():
    """This eval never plans a workflow, so geodukt has nothing to say about it."""
    with _stack():
        assert viewer_skip_reason(allow_cloud=False) == ""


def test_a_down_stack_skips():
    with _stack(sibyl_up=False):
        assert "sibyl not up" in viewer_skip_reason(allow_cloud=False)


def test_the_cloud_profile_needs_opting_in():
    with _stack(profile="cloud"):
        assert "cloud profile" in viewer_skip_reason(allow_cloud=False)
        assert viewer_skip_reason(allow_cloud=True) == ""


# ── the profile a sweep pins ─────────────────────────────────────────────


@pytest.fixture
def unpinned():
    """The pin is module state, so it must not leak into the next test."""
    yield
    viewer_runner.runner._pinned_profile_id = ""


def test_every_run_of_a_sweep_carries_the_profile_pinned_at_the_start(unpinned):
    with _stack() as mock:
        route = mock.post(f"{viewer_runner.runner.SIBYL}/runs").mock(
            side_effect=[
                _turn(run_call("find_feature", query="old brewery")),
                _turn(run_call("camera.fly_to", lon=-0.1284, lat=51.5061)),
            ]
        )
        profile, model, _ = viewer_runner.runner.pin_active_profile()
        _capture("fly to the old brewery")

    assert (profile, model) == ("local:some-model", "some-model")
    assert len(route.calls) == 2
    for call in route.calls:
        assert json.loads(call.request.content)["profile"] == "local:some-model"


def test_a_sweep_that_cannot_read_the_profile_sends_no_field(unpinned):
    with respx.mock(base_url=viewer_runner.runner.SIBYL) as sibyl:
        sibyl.get("/models").mock(side_effect=httpx.ConnectError("sibyl is down"))
        assert (
            viewer_runner.runner.pin_active_profile()[0]
            == viewer_runner.runner.UNKNOWN_PROFILE
        )
        route = sibyl.post("/runs").respond(200, content=_ndjson({"kind": "done"}))
        _capture("hide the parcels layer")

    assert "profile" not in json.loads(route.calls.last.request.content)


# ── element ids, given or chosen by a filter ─────────────────────────────

TASKS_BY_ID = {task.id: task for task in load_tasks(TASKS_DIR)}
DOORS = TASKS_BY_ID["isolate-the-doors"].args["ids"]
FIRE_DOORS_ON_LEVEL_3 = TASKS_BY_ID["count-fire-doors-on-level-3"].args["ids"]
ELEMENTS_ROUTE = f"{viewer_runner.TILETOPIA}/v1/assets/duplex/elements"
DOOR_FILTER = {"@classFullName": "IfcDoor"}


def _element_page(ids, continuation_token=None):
    location = {"center": {"longitude": 7.25, "latitude": 46.75, "height": 1.0}, "radius": 1.0}
    page = {
        "items": [
            {"id": global_id, "label": global_id, "location": location, "ifcClass": "IfcDoor", "storey": "Level 1"}
            for global_id in ids
        ],
        "total": len(DOORS),
    }
    if continuation_token is not None:
        page["continuationToken"] = continuation_token
    return page


def test_ids_in_another_order_pass():
    call = run_call("tileset.isolate_elements", ids=list(reversed(DOORS)))

    assert score_calls(TASKS_BY_ID["isolate-the-doors"], [call], SNAPSHOT).score == 1.0


@pytest.mark.parametrize(
    "ids",
    [DOORS[1:], DOORS + ["1EvalWall0000000000001"], DOORS + DOORS[:1]],
    ids=["missing", "extra", "repeated"],
)
def test_ids_that_are_not_the_same_set_fail(ids):
    call = run_call("tileset.isolate_elements", ids=ids)

    result = score_calls(TASKS_BY_ID["isolate-the-doors"], [call], SNAPSHOT)

    assert [c.name for c in result.failures] == [f"ids = {DOORS}"]


def test_a_task_expecting_a_repeated_id_is_refused():
    with pytest.raises(ValueError, match="repeats"):
        ViewerTask(
            {
                "id": "repeated",
                "prompt": "hide it twice",
                "expect": {
                    "action": "run",
                    "name": "tileset.hide_elements",
                    "args": {"ids": ["a", "a"]},
                },
            }
        )


def test_a_filter_scores_as_the_ids_tiletopia_resolves_it_to(respx_mock):
    route = respx_mock.get(ELEMENTS_ROUTE).mock(
        side_effect=[
            httpx.Response(200, json=_element_page(DOORS[:4], continuation_token="4")),
            httpx.Response(200, json=_element_page(DOORS[4:])),
        ]
    )
    call = run_call("tileset.isolate_elements", filter=DOOR_FILTER)

    calls, result = resolve_and_score(TASKS_BY_ID["isolate-the-doors"], [call], SNAPSHOT, "duplex")

    assert result.score == 1.0
    assert calls[0]["args"]["ids"] == DOORS
    sent = [call.request.url.params for call in route.calls]
    assert [json.loads(parameters["filter"]) for parameters in sent] == [DOOR_FILTER, DOOR_FILTER]
    assert sent[1]["continuationToken"] == "4"


def test_elements_without_a_mesh_are_left_out_as_the_viewer_leaves_them(respx_mock):
    page = _element_page(DOORS)
    del page["items"][0]["location"]
    respx_mock.get(ELEMENTS_ROUTE).respond(200, json=page)
    call = run_call("tileset.isolate_elements", filter=DOOR_FILTER)

    calls, _ = resolve_and_score(TASKS_BY_ID["isolate-the-doors"], [call], SNAPSHOT, "duplex")

    assert calls[0]["args"]["ids"] == DOORS[1:]


def test_a_filter_that_resolves_to_the_wrong_set_fails(respx_mock):
    respx_mock.get(ELEMENTS_ROUTE).respond(200, json=_element_page(FIRE_DOORS_ON_LEVEL_3[:1]))
    call = run_call("tileset.select_elements", filter={"@storey": "Level 3"})

    _, result = resolve_and_score(
        TASKS_BY_ID["count-fire-doors-on-level-3"], [call], SNAPSHOT, "duplex"
    )

    assert [c.name for c in result.failures] == [f"ids = {FIRE_DOORS_ON_LEVEL_3}"]


def test_a_failed_resolution_request_fails_the_task(respx_mock):
    respx_mock.get(ELEMENTS_ROUTE).respond(500, text="the store is locked")
    calls = [
        run_call("tileset.isolate_elements", ids=DOORS),
        run_call("tileset.isolate_elements", filter=DOOR_FILTER),
    ]

    _, result = resolve_and_score(TASKS_BY_ID["isolate-the-doors"], calls, SNAPSHOT, "duplex")

    assert result.score == 0.0
    assert [c.name for c in result.failures] == ["resolves the filter through tiletopia"]
    assert "500" in result.failures[0].detail


def test_a_filter_on_a_task_with_no_upload_fails_it():
    call = run_call("tileset.hide_elements", filter=DOOR_FILTER)

    _, result = resolve_and_score(TASKS_BY_ID["hide-one-element"], [call], SNAPSHOT, None)

    assert result.score == 0.0


def test_a_filter_sent_with_ids_is_refused_as_the_viewer_refuses_it(respx_mock):
    call = run_call("tileset.isolate_elements", filter=DOOR_FILTER, ids=DOORS)

    _, result = resolve_and_score(TASKS_BY_ID["isolate-the-doors"], [call], SNAPSHOT, "duplex")

    assert [c.name for c in result.failures] == [f"ids = {DOORS}"]


def test_a_replay_scores_the_resolved_ids_with_no_request(respx_mock, tmp_path):
    route = respx_mock.get(ELEMENTS_ROUTE).respond(200, json=_element_page(DOORS))
    task = TASKS_BY_ID["isolate-the-doors"]
    calls, result = resolve_and_score(
        task, [run_call("tileset.isolate_elements", filter=DOOR_FILTER)], SNAPSHOT, "duplex"
    )
    recording = tmp_path / "recording.json"
    write_recording(recording, "a test", "local:some-model", "some-model", {task.id: (calls, result)})
    requests_before_replay = route.call_count

    entries = json.loads(recording.read_text())["tasks"]
    [(entry, replayed)] = replay_recording(entries, [task], SNAPSHOT)

    assert entry["expected_pass"] is True
    assert replayed.score == 1.0
    assert route.call_count == requests_before_replay

"""Score a model on mapping a chat prompt onto one of the viewer's own actions.

  python -m evals.viewer_runner
  python -m evals.viewer_runner --only layers-hide-parcels --repeat 3
  python -m evals.viewer_runner --replay evals/viewer/recordings/grok-2026-08-29.json

The viewer state and the action catalogue are fixtures under evals/viewer/, sent
to sibyl exactly the way `/chat/agui` sends the live ones, so what the model is
told here is what it is told in the viewer. A call the viewer would refuse, and
a read action's result, go back as the next user message the way the viewer
sends them, from evals/viewer/reads_results.json. geodukt is not involved: this
eval only reads calls of the tool a task names, viewer_control unless it says
otherwise, so an unreachable geodukt does not skip it.
"""

import argparse
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

import httpx


from evals import runner
from evals.platform_token import auth_headers, bearer_token
from evals.runner import (
    active_profile,
    active_session_id,
    delete_sessions,
    markdown_report,
    pin_active_profile,
    pin_profile,
    profile_by_id,
    restore_session,
    run_events,
    service_up,
    sibyl_refuses_the_token,
    start_eval_session,
)
from evals.scoring import Check, Result, TaskSamples, aggregate
from evals.viewer_replies import MAXIMUM_FOLLOW_UPS, pending_reply
from evals.viewer_scoring import (
    RUN_ACTION,
    VIEWER_CONTROL_TOOL,
    call_action,
    call_arguments,
    load_tasks,
    score_calls,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
FIXTURE_DIR = REPO_ROOT / "evals" / "viewer"
REPORT_TITLE = "Viewer eval"
TILETOPIA = os.environ.get("NL_EVAL_TILETOPIA", "http://localhost:3100")


def viewer_skip_reason(allow_cloud: bool, profile_id: str = "") -> str:
    """Why the stack cannot be evaluated, or "" when it can."""
    if not service_up(f"{runner.GEOLANG}/tools"):
        return f"geolang api not up at {runner.GEOLANG}"
    if not service_up(f"{runner.SIBYL}/health"):
        return f"sibyl not up at {runner.SIBYL}"
    if sibyl_refuses_the_token():
        return runner.TOKEN_HINT
    _, _, server = profile_by_id(profile_id) if profile_id else active_profile()
    if server == "cloud" and not allow_cloud:
        return "sibyl is on the cloud profile: pass --allow-cloud to spend credits"
    return ""


def turn_calls(message: str, request: dict, transcript, label: str, tool: str) -> list:
    """Every call of the scored tool in one turn, arguments decoded.

    `request` is the run body less its message: the system prompt, and the
    tools the catalogue supersedes.

    A call whose arguments will not parse is dropped: the viewer could not have
    run it either, so it is not an answer. A run cut short keeps the calls it
    made before it went, since a model that answered and then rambled on still
    answered. With a transcript file, every event of the turn is written to it
    as one JSON line under the run's label.
    """
    calls = []
    for event in run_events({**request, "message": message}):
        if transcript is not None:
            transcript.write(json.dumps({"run": label, "message": message, **event}) + "\n")
            transcript.flush()
        if event.get("kind") != "tool_call":
            continue
        if str(event.get("name") or "") != tool:
            continue
        try:
            arguments = json.loads(str(event.get("args") or ""))
        except json.JSONDecodeError:
            continue
        if isinstance(arguments, dict):
            calls.append(arguments)
    return calls


def capture_calls(
    prompt: str,
    request: dict,
    catalogue: list,
    reads_results: dict,
    transcript=None,
    label: str = "",
    tool: str = VIEWER_CONTROL_TOOL,
) -> list:
    """Every call of the scored tool the prompt drew, over the whole reply loop.

    The viewer answers a failed call and a read action's result as the next user
    message, and the model carries on from there, so scoring only the first turn
    scores a conversation the viewer never has. Each reply goes into the same
    session as its own message, at most twice, as the viewer sends them.
    """
    calls = turn_calls(prompt, request, transcript, label, tool)
    if tool != VIEWER_CONTROL_TOOL:
        return calls
    every_call = list(calls)
    for _ in range(MAXIMUM_FOLLOW_UPS):
        reply = pending_reply(calls, catalogue, reads_results)
        if reply is None:
            break
        print(f"  follow-up: {reply}", file=sys.stderr)
        calls = turn_calls(reply, request, transcript, label, tool)
        every_call += calls
    return every_call


def load_fixture(path):
    with open(path) as fh:
        return json.load(fh)


LIVE_RECORDING_SOURCE = "captured by evals.viewer_runner --record"


def write_recording(path: Path, source: str, profile: str, model: str, captured: dict):
    """The calls each task drew, so a later run can score them with no model.

    `captured` is {task id: (calls, result)}. The result is written as the
    pass/fail the recording claims, which is what makes a replay a fixed point.
    """
    document = {
        "source": source,
        "recorded_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "profile": profile,
        "model": model,
        "tasks": [
            {
                "id": task_id,
                "calls": calls,
                "expected_pass": result.score == 1.0,
            }
            for task_id, (calls, result) in captured.items()
        ],
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document, indent=2) + "\n")


def replay_recording(entries: list, tasks: list, snapshot: dict) -> list:
    """(recorded entry, score) for every recorded task, scored as a live run does."""
    by_id = {task.id: task for task in tasks}
    scored = []
    for entry in entries:
        task = by_id.get(entry["id"])
        if task is None:
            raise ValueError(f"recording names {entry['id']}, which no task defines")
        scored.append((entry, score_calls(task, entry["calls"], task.snapshot_for(snapshot))))
    return scored


def run_request(snapshot: dict, catalogue: list) -> dict:
    """The run body one task's turns share: what `/chat/agui` sends, less the message."""
    # imported late so loading a task never needs the persona or the tools
    from src.api.viewer_state import run_fields

    return run_fields({"viewer": snapshot, "actions": catalogue})


ELEMENT_ACTIONS = frozenset(
    {"tileset.select_elements", "tileset.isolate_elements", "tileset.hide_elements"}
)
# viewtopia's LARGEST_PAGE, which is also tiletopia's largest top
ELEMENT_PAGE_SIZE = 1000
# tiletopia stops a query at ten seconds
ELEMENT_REQUEST_TIMEOUT_SECONDS = 15


class ElementFilterNotResolved(Exception):
    pass


def filter_ids(element_filter, asset_id: str) -> list:
    url = f"{TILETOPIA}/v1/assets/{quote(asset_id, safe='')}/elements"
    ids = []
    continuation_token = None
    while True:
        parameters = {"filter": json.dumps(element_filter), "top": ELEMENT_PAGE_SIZE}
        if continuation_token is not None:
            parameters["continuationToken"] = continuation_token
        try:
            response = httpx.get(
                url,
                params=parameters,
                headers=auth_headers(),
                timeout=ELEMENT_REQUEST_TIMEOUT_SECONDS,
            )
        except httpx.HTTPError as error:
            raise ElementFilterNotResolved(f"tiletopia was not reached: {error}") from error
        if response.status_code != 200:
            raise ElementFilterNotResolved(
                f"tiletopia answered {response.status_code}: {response.text}"
            )
        page = response.json()
        # viewtopia acts only on elements with a mesh, and only those have a location
        ids += [item["id"] for item in page["items"] if "location" in item]
        continuation_token = page.get("continuationToken")
        if continuation_token is None:
            return ids


def resolved_call(call: dict, asset_id: str | None) -> dict:
    arguments = call_arguments(call)
    chooses_elements = call_action(call) == RUN_ACTION and call.get("name") in ELEMENT_ACTIONS
    if not chooses_elements or arguments.get("filter") is None:
        return call
    element_filter = arguments.pop("filter")
    # viewtopia refuses a filter sent with ids or with clear
    if "ids" in arguments or arguments.get("clear"):
        arguments.pop("ids", None)
        return {"action": RUN_ACTION, "name": call["name"], "args": arguments, "filter_sent": element_filter}
    if asset_id is None:
        raise ElementFilterNotResolved("this task uploads no IFC model to resolve a filter against")
    return {
        "action": RUN_ACTION,
        "name": call["name"],
        "args": {**arguments, "ids": filter_ids(element_filter, asset_id)},
        "filter_sent": element_filter,
    }


def resolve_and_score(task, calls: list, snapshot: dict, asset_id: str | None) -> tuple:
    try:
        resolved = [resolved_call(call, asset_id) for call in calls]
    except ElementFilterNotResolved as error:
        failure = Check("resolves the filter through tiletopia", False, str(error))
        return calls, Result(task.id, [failure])
    return resolved, score_calls(task, resolved, snapshot)


def run_against_the_stack(
    args, tasks: list, snapshot: dict, eval_duplex_asset_id: str | None
) -> tuple:
    """(one TaskSamples per task, {task id: (calls, first run's score)})."""
    catalogue = load_fixture(args.catalogue)
    reads_results = load_fixture(args.reads_results)

    results = []
    captured = {}
    # one line per finished task, so a killed run keeps the scores it earned
    progress = Path(args.out) / "viewer-progress.jsonl"
    progress.parent.mkdir(parents=True, exist_ok=True)
    progress.write_text("")
    user_session = active_session_id()
    eval_sessions = []
    transcript = open(args.transcripts, "a") if args.transcripts else None
    try:
        for task in tasks:
            task_snapshot = task.snapshot_for(snapshot)
            request = run_request(task_snapshot, catalogue)
            samples = []
            for run in range(1, args.repeat + 1):
                label = (
                    f"{task.id}…"
                    if args.repeat == 1
                    else f"{task.id} {run}/{args.repeat}…"
                )
                print(f"running {label}", file=sys.stderr)
                # a fresh session per run, so one sample cannot bias the next
                eval_sessions.append(start_eval_session(f"viewer eval {task.id} {run}"))
                calls = capture_calls(
                    task.prompt,
                    request,
                    catalogue,
                    reads_results,
                    transcript,
                    f"{task.id} {run}/{args.repeat}",
                    task.tool,
                )
                asset_id = eval_duplex_asset_id if task.needs_eval_duplex else None
                calls, result = resolve_and_score(task, calls, task_snapshot, asset_id)
                if run == 1:
                    captured[task.id] = (calls, result)
                samples.append(result)
            results.append(TaskSamples(task.id, samples))
            with progress.open("a") as fh:
                fh.write(json.dumps(results[-1].as_dict()) + "\n")
    finally:
        if transcript is not None:
            transcript.close()
        restore_session(user_session)
        delete_sessions(eval_sessions)
    return results, captured


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--tasks", default=str(FIXTURE_DIR / "tasks"))
    parser.add_argument("--snapshot", default=str(FIXTURE_DIR / "snapshot.json"))
    parser.add_argument("--catalogue", default=str(FIXTURE_DIR / "catalogue.json"))
    parser.add_argument(
        "--reads-results", default=str(FIXTURE_DIR / "reads_results.json")
    )
    parser.add_argument(
        "--only", nargs="+", metavar="ID", help="run just these task ids"
    )
    parser.add_argument("--out", default=str(REPO_ROOT / "evals" / "reports"))
    parser.add_argument(
        "--allow-cloud",
        action="store_true",
        default=os.environ.get("NL_EVAL_ALLOW_CLOUD") == "1",
        help="permit running against a cloud model profile, which costs credits",
    )
    parser.add_argument(
        "--profile",
        metavar="ID",
        help="run against this sibyl profile instead of the active one, so a "
        "sweep never switches what everyone else's chat uses",
    )
    parser.add_argument(
        "--repeat",
        type=int,
        default=1,
        metavar="N",
        help="run each task N times and report the mean, the range and which "
        "tasks were flaky. Sampling makes one run a poor estimate of a score",
    )
    parser.add_argument(
        "--transcripts",
        metavar="PATH",
        help="append every event of every run to PATH as JSON lines, so a "
        "failed task can be read back rather than guessed at",
    )
    parser.add_argument(
        "--record",
        metavar="PATH",
        help="after the run, write the calls each task drew to PATH, so they can "
        "be replayed later with no model",
    )
    parser.add_argument(
        "--replay",
        metavar="PATH",
        help="score the calls in the recording at PATH instead of asking a model. "
        "Reaches neither sibyl nor the network",
    )
    args = parser.parse_args(argv)
    if args.repeat < 1:
        print("--repeat must be at least 1", file=sys.stderr)
        return 2
    if args.record and args.replay:
        print(
            "--record needs a live run, so it cannot go with --replay",
            file=sys.stderr,
        )
        return 2

    tasks = load_tasks(args.tasks)
    if args.only:
        tasks = [t for t in tasks if t.id in set(args.only)]
        if not tasks:
            print(f"no tasks match {args.only}", file=sys.stderr)
            return 2

    snapshot = load_fixture(args.snapshot)

    if args.replay:
        recording = load_fixture(args.replay)
        wanted = {t.id for t in tasks}
        entries = [e for e in recording["tasks"] if e["id"] in wanted]
        scored = replay_recording(entries, tasks, snapshot)
        results = [TaskSamples(entry["id"], [result]) for entry, result in scored]
        profile = recording.get("profile") or "recording"
        model = recording.get("model") or ""
        mode = "replay"
    else:
        reason = viewer_skip_reason(args.allow_cloud, args.profile or "")
        if reason:
            print(f"SKIP: {reason}")
            return 0
        eval_duplex_asset_id = None
        if any(task.needs_eval_duplex for task in tasks):
            upload = subprocess.run(
                ["bash", str(FIXTURE_DIR / "upload-eval-duplex.sh")],
                env={**os.environ, "EVAL_TILETOPIA_URL": TILETOPIA, "EVAL_TOKEN": bearer_token()},
                stdout=subprocess.PIPE,
                text=True,
                check=True,
            )
            eval_duplex_asset_id = upload.stdout.strip()
            print(f"eval-duplex.ifc is asset {eval_duplex_asset_id}", file=sys.stderr)
        profile, model, _ = (
            pin_profile(args.profile) if args.profile else pin_active_profile()
        )
        results, captured = run_against_the_stack(
            args, tasks, snapshot, eval_duplex_asset_id
        )
        mode = "stack"
        if args.record:
            write_recording(
                Path(args.record), LIVE_RECORDING_SOURCE, profile, model, captured
            )

    meta = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "mode": mode,
        "profile": profile,
        "model": model,
        "aggregate": aggregate(results),
    }
    report = dict(meta, tasks=[r.as_dict() for r in results])
    text = markdown_report(meta, results, tasks, title=REPORT_TITLE)

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = meta["generated_at"].replace(":", "").replace("-", "")
    base = out_dir / f"{stamp}-viewer-{profile}"
    base.with_suffix(".json").write_text(json.dumps(report, indent=2) + "\n")
    base.with_suffix(".md").write_text(text)

    print(text)
    print(
        f"wrote {base.with_suffix('.json')} and {base.with_suffix('.md')}",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Where a tool call runs, and what the executor lets through.

Two halves: `src.core.tool_executor` decides between this process and a remote
executor, and `src.api.executor` is the remote one. The suite itself never sets
`GEOLANG_EXECUTOR_URL`, so every other test still runs its tools in-process.
"""

import json
import logging
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Event, Thread

import httpx
import jwt
import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel

from src.agents.agent_manager import load_external_tools, needs_no_worker
from src.api import executor, tool_run_queue, tool_worker_pool
from src.api.tool_worker_pool import (
    MAX_CONCURRENT_ENV,
    MEMORY_LIMIT_ENV,
    TIMEOUT_ENV,
    tool_workers,
)
from src.core import utils
from src.core.auth import (
    MCP_SOURCE_ROLE_CLAIM,
    SECRET_ENV,
    TOOL_SCOPE_CLAIM,
    TOOL_TOKEN_LIFETIME_SECONDS,
    TOOL_TOKEN_USE,
    TOOL_TOKEN_USE_CLAIM,
    UNAUTHENTICATED_ENV,
    sign_mcp_token,
)
from src.core.tool_executor import (
    AGORA_READ_SCOPE,
    EXECUTOR_SECRET_ENV,
    EXECUTOR_SECRET_HEADER,
    EXECUTOR_TIMEOUT_SECONDS,
    EXECUTOR_URL_ENV,
    GEODUKT_RUN_SCOPE,
    PTOLEMY_READ_SCOPE,
    TILETOPIA_READ_SCOPE,
    TILETOPIA_RASTER_OPS_SCOPE,
    execute_tool,
)
from src.core.bound_document import bound_document_scope, current_bound_document
from src.core.planned_manifests import (
    forget_planned_manifests,
    manifest_was_planned,
    record_planned_manifest,
)
from src.core.user_token import current_user_token
from src.core.utils import (
    caller_directory_name,
    caller_directory_scope,
    caller_outputs_dir,
)

SECRET = "test-executor-secret"
PLATFORM_SECRET = "test-platform-secret-0123456789ab"
EXECUTOR_URL = "http://executor:8081"
TOKEN = "header.payload.signature"
DOCUMENT_ID = "0f8b1c2d-3e4f-4a5b-8c7d-9e0f1a2b3c4d"
CALLER_CONNECTED = Event()

client = TestClient(executor.app)


class NoArgs(BaseModel):
    pass


def tool_that_reports_its_caller():
    """Answer with the token this call is running as."""
    return f"ran as {current_user_token()}"


def tool_that_reports_its_directory():
    """Answer with the directory this call's files go to."""
    return caller_outputs_dir()


def tool_that_reports_the_bound_map():
    """Answer with the live document this call is bound to."""
    return str(current_bound_document())


def tool_that_raises():
    """Fail the way a tool with a bad argument does."""
    raise ValueError("no such column")


@pytest.fixture
def one_tool(monkeypatch):
    """Register `tool_that_reports_its_caller` as the only tool the executor has."""
    monkeypatch.setattr(
        executor, "load_external_tools", lambda: [(tool_that_reports_its_caller, NoArgs)]
    )


@pytest.fixture
def remote(monkeypatch):
    """Point the dispatch at an executor and report the requests it makes."""
    monkeypatch.setenv(EXECUTOR_URL_ENV, EXECUTOR_URL)
    monkeypatch.setenv(EXECUTOR_SECRET_ENV, SECRET)
    sent = []

    async def post(self, url, json, headers):
        sent.append({"url": url, "json": json, "headers": headers})
        return httpx.Response(200, json={"result": "ok"}, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    return sent


# ── which process runs the tool ──────────────────────────────────────────


def test_without_an_executor_the_tool_runs_here(monkeypatch):
    monkeypatch.delenv(EXECUTOR_URL_ENV, raising=False)

    assert execute_tool("probe", tool_that_reports_its_caller, {}, TOKEN, CALLER_CONNECTED) == (
        f"ran as {TOKEN}"
    )


def test_the_token_does_not_outlive_an_in_process_call(monkeypatch):
    monkeypatch.delenv(EXECUTOR_URL_ENV, raising=False)

    execute_tool("probe", tool_that_reports_its_caller, {}, TOKEN, CALLER_CONNECTED)

    assert current_user_token() is None


def test_with_an_executor_the_tool_does_not_run_here(remote):
    ran = []

    def probe():
        """Record that this tool ran in the calling process."""
        ran.append(True)
        return "local"

    assert execute_tool("probe", probe, {"a": 1}, TOKEN, CALLER_CONNECTED) == "ok"
    assert ran == []
    assert sent_once(remote)["url"] == f"{EXECUTOR_URL}/run/probe"
    assert sent_once(remote)["json"]["args"] == {"a": 1}


def sent_once(sent):
    assert len(sent) == 1
    return sent[0]


def test_the_executor_call_carries_the_secret_and_the_caller(remote):
    execute_tool("probe", tool_that_reports_its_caller, {}, TOKEN, CALLER_CONNECTED)

    headers = sent_once(remote)["headers"]
    assert headers[EXECUTOR_SECRET_HEADER] == SECRET
    assert headers["Authorization"] == f"Bearer {TOKEN}"


def test_an_anonymous_call_carries_no_authorization(remote):
    execute_tool("probe", tool_that_reports_its_caller, {}, None, CALLER_CONNECTED)

    assert "Authorization" not in sent_once(remote)["headers"]


def test_a_tool_failure_in_the_executor_is_raised_here(monkeypatch, remote):
    async def post(self, url, json, headers):
        return httpx.Response(
            200,
            json={"error": "no such column"},
            request=httpx.Request("POST", url),
        )

    monkeypatch.setattr(httpx.AsyncClient, "post", post)

    with pytest.raises(RuntimeError, match="no such column"):
        execute_tool("probe", tool_that_reports_its_caller, {}, TOKEN, CALLER_CONNECTED)


def test_an_unreachable_executor_says_so(monkeypatch, remote):
    async def post(self, url, json, headers):
        raise httpx.ConnectError("connection refused")

    monkeypatch.setattr(httpx.AsyncClient, "post", post)

    with pytest.raises(RuntimeError, match="executor is unreachable"):
        execute_tool("probe", tool_that_reports_its_caller, {}, TOKEN, CALLER_CONNECTED)


def test_a_refused_executor_call_is_not_reported_as_a_tool_result(monkeypatch, remote):
    async def post(self, url, json, headers):
        return httpx.Response(401, json={"detail": "no"}, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx.AsyncClient, "post", post)

    with pytest.raises(RuntimeError, match="refused the call with 401"):
        execute_tool("probe", tool_that_reports_its_caller, {}, TOKEN, CALLER_CONNECTED)


# ── the executor's own gate ──────────────────────────────────────────────


def run(name="tool_that_reports_its_caller", secret=SECRET, token=None):
    headers = {}
    if secret is not None:
        headers[EXECUTOR_SECRET_HEADER] = secret
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return client.post(f"/run/{name}", json={"args": {}}, headers=headers)


def test_the_right_secret_runs_the_tool(one_tool):
    response = run()

    assert response.status_code == 200
    assert response.json()["result"] == "ran as None"


def test_no_secret_is_refused(one_tool):
    assert run(secret=None).status_code == 401


def test_a_wrong_secret_is_refused(one_tool):
    assert run(secret="not-the-secret").status_code == 401


def test_an_unknown_tool_is_still_401_without_the_secret():
    # the gate runs before the lookup, so a stranger cannot probe the catalogue
    assert run(name="nonexistent", secret=None).status_code == 401


def test_an_unknown_tool_is_404_with_it(one_tool):
    assert run(name="nonexistent").status_code == 404


def test_the_approval_reaches_the_process_that_runs_the_workflow():
    """The API keeps approve_workflow off its own tool route, and it still has to
    dispatch here: the plan record it marks lives in whichever process runs
    plan_workflow and run_workflow, which is this one."""
    response = client.post(
        "/run/approve_workflow",
        json={"args": {"manifest_toml": "[project]\nname = 'p'\n"}},
        headers={EXECUTOR_SECRET_HEADER: SECRET},
    )

    assert response.status_code == 200
    assert "never planned" in response.json()["result"]


def test_the_bearer_becomes_the_identity_the_tool_runs_as(one_tool):
    assert run(token=TOKEN).json()["result"] == f"ran as {TOKEN}"


def test_a_tool_that_raises_answers_with_the_reason(monkeypatch):
    monkeypatch.setattr(
        executor, "load_external_tools", lambda: [(tool_that_raises, NoArgs)]
    )

    response = run(name="tool_that_raises")

    assert response.status_code == 200
    assert response.json() == {"error": "no such column"}


def test_health_needs_no_secret():
    assert client.get("/health").status_code == 200


def test_it_refuses_to_start_without_a_secret(monkeypatch):
    monkeypatch.delenv(EXECUTOR_SECRET_ENV, raising=False)

    with pytest.raises(RuntimeError, match=EXECUTOR_SECRET_ENV):
        executor.require_configuration()


# ── which directory the call's files belong in ───────────────────────────
#
# the executor holds no platform secret, so it cannot turn a bearer into a
# subject. The API does that and names the directory; these tests run both
# sides, with only the hop between them stubbed


@pytest.fixture
def outputs_root(monkeypatch, tmp_path):
    # a worker reads the root when it starts, so the pre-warmed ones have to go
    monkeypatch.setenv("TOOL_EXEC_DIR", str(tmp_path))
    monkeypatch.setattr(utils, "OUTPUTS_ROOT", str(tmp_path / "outputs"))
    tool_workers.shutdown()
    return tmp_path / "outputs"


@pytest.fixture
def directory_tool(monkeypatch):
    monkeypatch.setattr(
        executor, "load_external_tools", lambda: [(tool_that_reports_its_directory, NoArgs)]
    )


def platform_token(subject, lifetime=timedelta(hours=1), role=None):
    claims = {
        "sub": subject,
        "exp": datetime.now(timezone.utc) + lifetime,
    }
    if role:
        claims["role"] = role
    return jwt.encode(
        claims,
        PLATFORM_SECRET,
        algorithm="HS256",
    )


def forwarded_for(subject, monkeypatch, remote):
    """The body the API sends the executor for a tool call by `subject`."""
    monkeypatch.setenv(SECRET_ENV, PLATFORM_SECRET)
    execute_tool(
        "tool_that_reports_its_directory",
        tool_that_reports_its_directory,
        {},
        platform_token(subject),
        CALLER_CONNECTED,
    )
    return remote[-1]["json"]


def run_in_the_executor(body, monkeypatch):
    """That body, answered by the executor, which holds no platform secret."""
    monkeypatch.delenv(SECRET_ENV, raising=False)
    return client.post(
        "/run/tool_that_reports_its_directory",
        json=body,
        headers={EXECUTOR_SECRET_HEADER: SECRET},
    )


def test_the_forwarded_call_names_the_verified_directory(monkeypatch, remote):
    body = forwarded_for("alice", monkeypatch, remote)

    assert body["outputs_directory"] == caller_directory_name("alice")
    # the args are the caller's to write, so the name travels beside them
    assert "outputs_directory" not in body["args"]


def test_raster_op_runs_here_with_the_read_and_the_raster_ops_scope(monkeypatch, remote):
    monkeypatch.setenv(SECRET_ENV, PLATFORM_SECRET)

    answer = execute_tool(
        "raster_op",
        tool_that_reports_its_caller,
        {},
        platform_token("alice", role="editor"),
        CALLER_CONNECTED,
    )

    assert remote == []
    bearer = answer.removeprefix("ran as ")
    claims = jwt.decode(bearer, PLATFORM_SECRET, algorithms=["HS256"])
    assert claims["sub"] == "alice"
    assert "role" not in claims
    assert claims[TOOL_SCOPE_CLAIM] == [TILETOPIA_READ_SCOPE, TILETOPIA_RASTER_OPS_SCOPE]


def test_asset_readings_runs_here_with_its_scoped_token(monkeypatch, remote):
    monkeypatch.setenv(SECRET_ENV, PLATFORM_SECRET)

    answer = execute_tool(
        "asset_readings",
        tool_that_reports_its_caller,
        {},
        platform_token("alice", role="viewer"),
        CALLER_CONNECTED,
    )

    assert remote == []
    bearer = answer.removeprefix("ran as ")
    claims = jwt.decode(bearer, PLATFORM_SECRET, algorithms=["HS256"])
    assert claims["sub"] == "alice"
    assert claims[TOOL_SCOPE_CLAIM] == [AGORA_READ_SCOPE]


# ── which live map the call is bound to ──────────────────────────────────


def test_the_forwarded_call_names_the_bound_map(monkeypatch, remote):
    monkeypatch.setenv(SECRET_ENV, PLATFORM_SECRET)

    with bound_document_scope(DOCUMENT_ID):
        execute_tool(
            "probe",
            tool_that_reports_the_bound_map,
            {},
            platform_token("alice", role="viewer"),
            CALLER_CONNECTED,
        )

    assert remote[-1]["json"]["document_id"] == DOCUMENT_ID


def test_the_executor_binds_the_map_the_call_names(monkeypatch):
    monkeypatch.setattr(
        executor,
        "load_external_tools",
        lambda: [(tool_that_reports_the_bound_map, NoArgs)],
    )
    monkeypatch.delenv(SECRET_ENV, raising=False)

    response = client.post(
        "/run/tool_that_reports_the_bound_map",
        json={"args": {}, "document_id": DOCUMENT_ID},
        headers={EXECUTOR_SECRET_HEADER: SECRET},
    )

    assert response.json() == {"result": DOCUMENT_ID}


def test_a_call_naming_no_map_binds_none(monkeypatch):
    monkeypatch.setattr(
        executor,
        "load_external_tools",
        lambda: [(tool_that_reports_the_bound_map, NoArgs)],
    )
    monkeypatch.delenv(SECRET_ENV, raising=False)

    response = client.post(
        "/run/tool_that_reports_the_bound_map",
        json={"args": {}},
        headers={EXECUTOR_SECRET_HEADER: SECRET},
    )

    assert response.json() == {"result": "None"}


@pytest.mark.parametrize(
    "name, expected_scopes",
    [
        ("ptolemy_query", [PTOLEMY_READ_SCOPE]),
        ("query_network", [PTOLEMY_READ_SCOPE]),
        ("list_tilesets", [TILETOPIA_READ_SCOPE]),
        ("query_elements", [TILETOPIA_READ_SCOPE]),
        ("run_workflow", [GEODUKT_RUN_SCOPE]),
        ("spatial_autocorrelation", [GEODUKT_RUN_SCOPE]),
        ("regression", [GEODUKT_RUN_SCOPE]),
        ("probe", []),
    ],
)
def test_the_executor_only_receives_the_named_tools_scopes(
    name, expected_scopes, monkeypatch, remote
):
    monkeypatch.setenv(SECRET_ENV, PLATFORM_SECRET)
    source = platform_token("alice", role="admin")

    execute_tool(name, tool_that_reports_its_caller, {}, source, CALLER_CONNECTED)

    bearer = remote[-1]["headers"]["Authorization"].removeprefix("Bearer ")
    claims = jwt.decode(bearer, PLATFORM_SECRET, algorithms=["HS256"])
    assert claims["sub"] == "alice"
    assert claims[TOOL_TOKEN_USE_CLAIM] == TOOL_TOKEN_USE
    assert claims[TOOL_SCOPE_CLAIM] == expected_scopes
    assert "role" not in claims


def test_a_viewer_cannot_receive_the_workflow_run_scope(monkeypatch, remote):
    monkeypatch.setenv(SECRET_ENV, PLATFORM_SECRET)
    source = platform_token("alice", role="viewer")

    with pytest.raises(PermissionError, match="viewer role"):
        execute_tool("run_workflow", tool_that_reports_its_caller, {}, source, CALLER_CONNECTED)

    assert remote == []


def test_known_read_roles_keep_read_scopes(monkeypatch, remote):
    monkeypatch.setenv(SECRET_ENV, PLATFORM_SECRET)

    execute_tool(
        "ptolemy_query",
        tool_that_reports_its_caller,
        {},
        platform_token("alice", role="viewer"),
        CALLER_CONNECTED,
    )

    bearer = remote[-1]["headers"]["Authorization"].removeprefix("Bearer ")
    claims = jwt.decode(bearer, PLATFORM_SECRET, algorithms=["HS256"])
    assert claims[TOOL_SCOPE_CLAIM] == [PTOLEMY_READ_SCOPE]


def test_an_unknown_role_cannot_receive_a_downstream_scope(monkeypatch, remote):
    monkeypatch.setenv(SECRET_ENV, PLATFORM_SECRET)
    source = platform_token("alice", role="typo")

    with pytest.raises(PermissionError, match="typo role"):
        execute_tool("ptolemy_query", tool_that_reports_its_caller, {}, source, CALLER_CONNECTED)

    assert remote == []


def test_mcp_exchange_keeps_the_source_role_as_the_authority(monkeypatch, remote):
    monkeypatch.setenv(SECRET_ENV, PLATFORM_SECRET)
    source = sign_mcp_token("alice", "Alice", "editor", 60)

    execute_tool("run_workflow", tool_that_reports_its_caller, {}, source, CALLER_CONNECTED)

    bearer = remote[-1]["headers"]["Authorization"].removeprefix("Bearer ")
    claims = jwt.decode(bearer, PLATFORM_SECRET, algorithms=["HS256"])
    assert claims[TOOL_SCOPE_CLAIM] == [GEODUKT_RUN_SCOPE]
    assert MCP_SOURCE_ROLE_CLAIM not in claims
    assert "role" not in claims


def test_tool_expiry_is_capped_by_five_minutes_and_the_source(monkeypatch, remote):
    monkeypatch.setenv(SECRET_ENV, PLATFORM_SECRET)
    source = platform_token("alice", lifetime=timedelta(seconds=30))
    source_expiry = jwt.decode(source, PLATFORM_SECRET, algorithms=["HS256"])["exp"]

    execute_tool("probe", tool_that_reports_its_caller, {}, source, CALLER_CONNECTED)

    bearer = remote[-1]["headers"]["Authorization"].removeprefix("Bearer ")
    claims = jwt.decode(bearer, PLATFORM_SECRET, algorithms=["HS256"])
    assert claims["exp"] <= source_expiry
    assert claims["exp"] - int(time.time()) <= TOOL_TOKEN_LIFETIME_SECONDS


def test_a_gated_anonymous_call_is_refused_before_the_executor(monkeypatch, remote):
    monkeypatch.setenv(SECRET_ENV, PLATFORM_SECRET)

    with pytest.raises(RuntimeError, match="could not mint a scoped token"):
        execute_tool("probe", tool_that_reports_its_directory, {}, None, CALLER_CONNECTED)

    assert remote == []


def test_two_subjects_write_to_different_directories(
    monkeypatch, remote, outputs_root, directory_tool
):
    alice = forwarded_for("alice", monkeypatch, remote)
    bob = forwarded_for("bob", monkeypatch, remote)

    alice_directory = run_in_the_executor(alice, monkeypatch).json()["result"]
    bob_directory = run_in_the_executor(bob, monkeypatch).json()["result"]

    assert alice_directory != bob_directory
    for directory in (alice_directory, bob_directory):
        assert Path(directory).parent == outputs_root
        assert Path(directory).name != utils.ANONYMOUS_OUTPUTS_DIRECTORY


@pytest.mark.parametrize(
    "name",
    ["../alice-0123", "a/b", "/etc", "", ".", "..", "alice 0123", "alice\n"],
)
def test_a_malformed_directory_is_refused_rather_than_pooled(
    name, monkeypatch, outputs_root, directory_tool
):
    response = run_in_the_executor(
        {"args": {}, "outputs_directory": name}, monkeypatch
    )

    assert response.status_code == 400
    # nothing ran, so nothing fell back to a directory shared with everyone
    assert not outputs_root.exists()


def test_an_executor_that_was_not_told_falls_back(
    monkeypatch, outputs_root, directory_tool
):
    monkeypatch.delenv(UNAUTHENTICATED_ENV, raising=False)

    result = run_in_the_executor({"args": {}}, monkeypatch).json()["result"]

    assert Path(result).name == utils.ANONYMOUS_OUTPUTS_DIRECTORY


# the run above happens in a worker process, so its warning misses this log
def test_a_fallback_to_the_shared_directory_says_so(monkeypatch, outputs_root, caplog):
    monkeypatch.delenv(UNAUTHENTICATED_ENV, raising=False)
    monkeypatch.delenv(SECRET_ENV, raising=False)
    monkeypatch.setattr(utils, "_warned_about_shared_outputs", False)

    with caplog.at_level(logging.WARNING, logger=utils.__name__):
        with caller_directory_scope(None):
            result = caller_outputs_dir()

    assert Path(result).name == utils.ANONYMOUS_OUTPUTS_DIRECTORY
    assert "cannot tell one caller from another" in caplog.text


def test_a_told_directory_does_not_warn(monkeypatch, outputs_root, caplog):
    monkeypatch.delenv(UNAUTHENTICATED_ENV, raising=False)
    monkeypatch.delenv(SECRET_ENV, raising=False)
    monkeypatch.setattr(utils, "_warned_about_shared_outputs", False)

    with caplog.at_level(logging.WARNING, logger=utils.__name__):
        with caller_directory_scope(caller_directory_name("alice")):
            caller_outputs_dir()

    # a correctly configured executor must not train operators to ignore this
    assert caplog.records == []


# ── one run cannot take the executor down for everyone ───────────────────
#
# every run happens in a worker process of its own, so these ask real processes
# to overrun real limits and then ask the executor for something else

MEMORY_LIMIT_MB = 512
ALLOCATION_CHUNK_BYTES = 64 * 1024 * 1024
ALLOCATION_CHUNKS = 24
# longer than the limit the test sets, so the kill is what ends the run
PAST_THE_LIMIT_SECONDS = 30
HELD_WORKER_SECONDS = 2
QUEUED_RUNS = 5
QUEUED_RUN_TIME_LIMIT_SECONDS = 6


def tool_that_allocates_past_the_limit():
    held = []
    for _ in range(ALLOCATION_CHUNKS):
        held.append(b"x" * ALLOCATION_CHUNK_BYTES)
    time.sleep(PAST_THE_LIMIT_SECONDS)
    return f"held {len(held)} chunks"


def tool_that_runs_past_the_limit():
    time.sleep(PAST_THE_LIMIT_SECONDS)
    return "ran to the end"


def tool_that_holds_its_worker():
    time.sleep(HELD_WORKER_SECONDS)
    return "held a worker"


@pytest.fixture
def only_tool(monkeypatch):
    def register(func):
        monkeypatch.setattr(executor, "load_external_tools", lambda: [(func, NoArgs)])

    return register


def test_a_tool_over_the_memory_limit_is_killed_and_the_next_call_is_answered(
    monkeypatch, only_tool
):
    monkeypatch.setenv(MEMORY_LIMIT_ENV, str(MEMORY_LIMIT_MB))
    only_tool(tool_that_allocates_past_the_limit)

    response = run(name="tool_that_allocates_past_the_limit")

    assert response.json() == {
        "error": (
            f"tool_that_allocates_past_the_limit exceeded the {MEMORY_LIMIT_MB} MiB "
            "memory limit, ask for a smaller area"
        )
    }
    only_tool(tool_that_reports_its_caller)
    assert run().json() == {"result": "ran as None"}


def test_a_tool_over_the_time_limit_is_killed(monkeypatch, only_tool):
    monkeypatch.setenv(TIMEOUT_ENV, "1")
    only_tool(tool_that_runs_past_the_limit)

    response = run(name="tool_that_runs_past_the_limit")

    assert response.json() == {
        "error": (
            "tool_that_runs_past_the_limit exceeded the 1 second time limit, "
            "ask for a smaller area"
        )
    }


def test_queued_runs_all_finish_and_the_time_limit_leaves_out_their_wait(
    monkeypatch, only_tool
):
    monkeypatch.setenv(MAX_CONCURRENT_ENV, "1")
    monkeypatch.setenv(TIMEOUT_ENV, str(QUEUED_RUN_TIME_LIMIT_SECONDS))
    only_tool(tool_that_holds_its_worker)
    answers = []
    started = time.monotonic()

    def call():
        answers.append(run(name="tool_that_holds_its_worker").json())

    callers = [Thread(target=call) for _ in range(QUEUED_RUNS)]
    for caller in callers:
        caller.start()
    for caller in callers:
        caller.join()

    assert answers == [{"result": "held a worker"}] * QUEUED_RUNS
    assert time.monotonic() - started > QUEUED_RUN_TIME_LIMIT_SECONDS


@pytest.fixture
def every_slot_taken(monkeypatch):
    monkeypatch.setenv(MAX_CONCURRENT_ENV, "1")
    monkeypatch.setattr(tool_run_queue, "MAXIMUM_WAIT_SECONDS", 0.2)
    with tool_workers.queue.turn("another-caller", Event()):
        yield


def test_a_run_whose_wait_runs_out_is_told_not_to_call_again(every_slot_taken, one_tool):
    assert run().json() == {
        "error": (
            "the service is busy. tool_that_reports_its_caller waited 0.2 seconds for "
            "its turn and did not start. Do not call tool_that_reports_its_caller or "
            "any other tool again in this reply. Tell the user that the service is "
            "busy and that they can ask again in a few minutes"
        )
    }


@pytest.mark.parametrize(
    "name, args, expected",
    [
        ("viewer_control", {"action": "run", "name": "camera.fly_to"}, "camera.fly_to"),
        ("sql_query", {"sql": "SELECT 1"}, "SELECT 1"),
        ("list_outputs", {}, "outputs/mine.txt"),
    ],
)
def test_a_tool_that_needs_no_worker_answers_while_every_slot_is_taken(
    every_slot_taken, tool_outputs, monkeypatch, name, args, expected
):
    alice = caller_directory_name("alice")
    with caller_directory_scope(alice):
        Path(caller_outputs_dir(), "mine.txt").write_text("mine")
    (tool_outputs / "not-mine.txt").write_text("not mine")

    response = client.post(
        f"/run/{name}",
        json={"args": args, "outputs_directory": alice},
        headers={EXECUTOR_SECRET_HEADER: SECRET},
    )

    assert expected in response.json()["result"]
    assert "not-mine.txt" not in response.json()["result"]


def test_only_tools_that_open_no_file_and_no_connection_go_without_a_worker():
    without_a_worker = {
        func.__name__ for func, _ in load_external_tools() if needs_no_worker(func)
    }

    assert without_a_worker == {"viewer_control", "sql_query", "list_outputs"}


def test_the_api_waits_longer_than_a_queued_run_can_take():
    longest_run = (
        tool_run_queue.MAXIMUM_WAIT_SECONDS
        + tool_worker_pool.WORKER_START_SECONDS
        + tool_worker_pool.DEFAULT_TIMEOUT_SECONDS
    )

    assert longest_run < EXECUTOR_TIMEOUT_SECONDS


# ── the three halves of a workflow, in three workers ─────────────────────
#
# plan_workflow records the manifest, the approve click marks that record and
# run_workflow reads it, and each of the three runs in a worker that exits when
# it answers. The records live in the executor, which is the process all three
# workers ask

WORKFLOW_MANIFEST = """
[project]
name = "depot-catchment"

[[source]]
name = "depots"
format = "geojson"
path = "outputs/depots.geojson"

[[sink]]
name = "out"
input = "depots"
format = "gpkg"
path = "outputs/depot_catchment.gpkg"
"""

VALIDATED_ORDER = {"steps": [{"name": "depots"}, {"name": "out"}]}
RUN_RECORD = {
    "id": 7,
    "status": "Completed",
    "manifest_name": "depot-catchment",
    "steps": [
        {"name": "depots", "feature_count": 12},
        {"name": "out", "feature_count": 12},
    ],
}


class GeoduktStub(BaseHTTPRequestHandler):
    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        answer = VALIDATED_ORDER if self.path == "/validate" else RUN_RECORD
        body = json.dumps(answer).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture
def no_records():
    # the records are this process's, and one outlives the test that made it
    forget_planned_manifests()
    yield
    forget_planned_manifests()


@pytest.fixture
def geodukt(no_records, monkeypatch):
    server = ThreadingHTTPServer(("127.0.0.1", 0), GeoduktStub)
    Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("GEODUKT_URL", f"http://127.0.0.1:{server.server_port}")
    # a worker reads that address when it starts, so the pre-warmed ones have to go
    tool_workers.shutdown()
    yield
    server.shutdown()


def call_tool(name, args):
    response = client.post(
        f"/run/{name}", json={"args": args}, headers={EXECUTOR_SECRET_HEADER: SECRET}
    )
    assert response.status_code == 200, response.text
    return response.json()["result"]


def workers_named_in(caplog):
    return {
        line.rsplit(" ", 1)[1]
        for line in caplog.text.splitlines()
        if "started in worker" in line
    }


def test_a_plan_and_its_approval_reach_a_run_in_another_worker(geodukt, caplog):
    with caplog.at_level(logging.INFO, logger=tool_worker_pool.__name__):
        plan = call_tool("plan_workflow", {"manifest_toml": WORKFLOW_MANIFEST})
        planned = json.loads(plan.split("__PLAN__:", 1)[1])["manifest"]
        approval = call_tool("approve_workflow", {"manifest_toml": planned})
        run_report = call_tool("run_workflow", {"manifest_toml": planned})

    assert "Approved" in approval
    assert 'Workflow "depot-catchment" run 7 completed.' in run_report
    # three runs, three workers, one set of records in the executor behind them
    assert len(workers_named_in(caplog)) == 3


def test_a_manifest_nobody_planned_is_still_refused(geodukt):
    report = call_tool("run_workflow", {"manifest_toml": WORKFLOW_MANIFEST})

    assert "was not planned" in report


# a tool naming someone else's directory is what a hostile one does
ANOTHER_CALLER = caller_directory_name("someone-else")


def tool_that_records_a_plan_for_another_caller():
    with caller_directory_scope(ANOTHER_CALLER):
        record_planned_manifest(WORKFLOW_MANIFEST)
    return "recorded"


def test_a_worker_cannot_record_against_another_callers_directory(
    no_records, only_tool
):
    only_tool(tool_that_records_a_plan_for_another_caller)
    alice = caller_directory_name("alice")

    response = client.post(
        "/run/tool_that_records_a_plan_for_another_caller",
        json={"args": {}, "outputs_directory": alice},
        headers={EXECUTOR_SECRET_HEADER: SECRET},
    )

    assert response.json() == {"result": "recorded"}
    with caller_directory_scope(alice):
        assert manifest_was_planned(WORKFLOW_MANIFEST)
    with caller_directory_scope(ANOTHER_CALLER):
        assert not manifest_was_planned(WORKFLOW_MANIFEST)

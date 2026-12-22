import http.client
import json
import os
import signal
import subprocess
import time
from contextlib import asynccontextmanager, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Event, Thread

import httpx
import pytest
import uvicorn
from pydantic import BaseModel
from starlette.applications import Starlette
from starlette.routing import Route

from src.agents.agent_manager import load_external_tools
from src.api import executor, mcp_server, server, tool_worker_pool
from src.api.mcp_server import MCP_PATH
from src.api.tool_worker_pool import MAX_CONCURRENT_ENV, tool_workers
from src.core.auth import SECRET_ENV
from src.core.tool_executor import (
    EXECUTOR_SECRET_ENV,
    EXECUTOR_SECRET_HEADER,
    EXECUTOR_URL_ENV,
)

EXECUTOR_SECRET = "test-executor-secret"
BLOCKED_SECONDS = 600
# a fresh worker imports the geo stack, slowly on a loaded machine
EVENTUALLY_SECONDS = 180.0
POLL_SECONDS = 0.05
BLOCKING_TOOL = "tool_that_starts_a_child_and_blocks"
ANSWERING_TOOL = "tool_that_answers"
ANSWER = "answered"
ANOTHER_CALLER = "another-caller"
# over the 40 threads anyio starts with
WAITING_CALLS = 60


class PidsFileArgs(BaseModel):
    pids_file: str


class NoArgs(BaseModel):
    pass


def tool_that_starts_a_child_and_blocks(pids_file: str):
    child = subprocess.Popen(["sleep", str(BLOCKED_SECONDS)])
    Path(pids_file).write_text(f"{os.getpid()} {child.pid}")
    child.wait()
    return "ran to the end"


def tool_that_answers():
    return ANSWER


TOOLS = [
    (tool_that_starts_a_child_and_blocks, PidsFileArgs),
    (tool_that_answers, NoArgs),
]


def eventually(condition) -> bool:
    deadline = time.monotonic() + EVENTUALLY_SECONDS
    while not condition():
        if time.monotonic() >= deadline:
            return False
        time.sleep(POLL_SECONDS)
    return True


def is_running(pid: int) -> bool:
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return False
    # the state field follows the command name, which can itself hold spaces
    return stat.rsplit(")", 1)[1].split()[0] != "Z"


@contextmanager
def serving(app, lifespan="off", **config):
    server_under_test = uvicorn.Server(
        uvicorn.Config(
            app,
            host="127.0.0.1",
            port=0,
            lifespan=lifespan,
            log_level="warning",
            **config,
        )
    )
    thread = Thread(target=server_under_test.run, daemon=True)
    thread.start()
    assert eventually(lambda: server_under_test.started)
    try:
        yield server_under_test
    finally:
        server_under_test.should_exit = True
        server_under_test.force_exit = True
        thread.join()


def port_of(server_under_test) -> int:
    return server_under_test.servers[0].sockets[0].getsockname()[1]


def post_without_waiting(port: int, path: str, body: dict, headers: dict | None = None):
    connection = http.client.HTTPConnection("127.0.0.1", port)
    connection.request(
        "POST",
        path,
        body=json.dumps(body),
        headers={"Content-Type": "application/json", **(headers or {})},
    )
    return connection


@pytest.fixture
def pids_file(tmp_path):
    path = tmp_path / "pids"
    yield path
    # a failing test leaves its worker holding a slot the next test needs
    if path.exists():
        tool_worker_pool._kill(int(path.read_text().split()[0]))


def worker_and_child(pids_file: Path) -> list[int]:
    assert eventually(
        lambda: pids_file.exists() and len(pids_file.read_text().split()) == 2
    )
    pids = [int(pid) for pid in pids_file.read_text().split()]
    assert all(is_running(pid) for pid in pids)
    return pids


def run_has_ended(pids: list[int]) -> bool:
    return (
        eventually(lambda: not any(is_running(pid) for pid in pids))
        and eventually(lambda: not tool_workers.queue._running)
    )


@pytest.fixture
def one_slot(monkeypatch):
    monkeypatch.setenv(MAX_CONCURRENT_ENV, "1")
    monkeypatch.setenv(EXECUTOR_SECRET_ENV, EXECUTOR_SECRET)
    monkeypatch.delenv(SECRET_ENV, raising=False)
    monkeypatch.setattr(executor, "load_external_tools", lambda: TOOLS)


def test_a_caller_leaving_the_api_ends_the_worker_and_frees_the_slot(
    monkeypatch, one_slot, pids_file
):
    monkeypatch.setattr(server, "load_external_tools", lambda: TOOLS)
    with serving(executor.app) as executor_server:
        monkeypatch.setenv(
            EXECUTOR_URL_ENV, f"http://127.0.0.1:{port_of(executor_server)}"
        )
        with serving(server.app) as api:
            connection = post_without_waiting(
                port_of(api),
                f"/tools/{BLOCKING_TOOL}",
                {"args": {"pids_file": str(pids_file)}},
            )
            pids = worker_and_child(pids_file)

            connection.close()

            assert run_has_ended(pids)
            answer = httpx.post(
                f"http://127.0.0.1:{port_of(api)}/tools/{ANSWERING_TOOL}",
                json={"args": {}},
                timeout=EVENTUALLY_SECONDS,
            )
            assert answer.json() == {"result": ANSWER}


def test_a_notify_run_outlives_its_caller_and_reports_to_the_session(
    monkeypatch, one_slot, pids_file
):
    notes = []

    async def record_note(message, thread_id, authorization):
        notes.append(message)

    monkeypatch.setattr(server, "notify_agent", record_note)
    monkeypatch.setattr(server, "load_external_tools", lambda: TOOLS)
    with serving(executor.app) as executor_server:
        monkeypatch.setenv(
            EXECUTOR_URL_ENV, f"http://127.0.0.1:{port_of(executor_server)}"
        )
        with serving(server.app) as api:
            connection = post_without_waiting(
                port_of(api),
                f"/tools/{BLOCKING_TOOL}",
                {"args": {"pids_file": str(pids_file)}, "notify": True},
            )
            pids = worker_and_child(pids_file)

            connection.close()
            # uvicorn reports the disconnect within this time on an idle machine
            time.sleep(1)

            assert all(is_running(pid) for pid in pids)
            os.kill(pids[1], signal.SIGKILL)
            assert eventually(lambda: notes)
            assert "ran to the end" in notes[0]


def test_a_caller_leaving_the_executor_ends_the_worker(one_slot, pids_file):
    with serving(executor.app) as executor_server:
        connection = post_without_waiting(
            port_of(executor_server),
            f"/run/{BLOCKING_TOOL}",
            {"args": {"pids_file": str(pids_file)}},
            {EXECUTOR_SECRET_HEADER: EXECUTOR_SECRET},
        )
        pids = worker_and_child(pids_file)

        connection.close()

        assert run_has_ended(pids)


def test_a_caller_leaving_the_queue_gives_up_its_place_before_a_slot_is_free(one_slot):
    with serving(executor.app) as executor_server:
        with tool_workers.queue.turn(ANOTHER_CALLER, Event()):
            connection = post_without_waiting(
                port_of(executor_server),
                f"/run/{ANSWERING_TOOL}",
                {"args": {}},
                {EXECUTOR_SECRET_HEADER: EXECUTOR_SECRET},
            )
            assert eventually(lambda: tool_workers.queue._waiting)

            connection.close()

            assert eventually(lambda: not tool_workers.queue._waiting)


def test_many_waiting_calls_leave_threads_for_a_tool_that_needs_no_worker(
    monkeypatch, one_slot
):
    monkeypatch.setattr(
        executor, "load_external_tools", lambda: [*TOOLS, *load_external_tools()]
    )
    headers = {EXECUTOR_SECRET_HEADER: EXECUTOR_SECRET}
    with serving(executor.app, lifespan="on") as executor_server:
        port = port_of(executor_server)
        with tool_workers.queue.turn(ANOTHER_CALLER, Event()):
            waiting = [
                post_without_waiting(port, f"/run/{ANSWERING_TOOL}", {"args": {}}, headers)
                for _ in range(WAITING_CALLS)
            ]
            assert eventually(
                lambda: sum(map(len, list(tool_workers.queue._waiting.values())))
                == WAITING_CALLS
            )

            answer = httpx.post(
                f"http://127.0.0.1:{port}/run/viewer_control",
                json={"args": {"action": "run", "name": "camera.fly_to"}},
                headers=headers,
                timeout=EVENTUALLY_SECONDS,
            )

            assert "camera.fly_to" in answer.json()["result"]
            for connection in waiting:
                connection.close()
            assert eventually(lambda: not tool_workers.queue._waiting)


def test_a_cancelled_executor_request_ends_the_worker(one_slot, pids_file):
    with serving(executor.app, timeout_graceful_shutdown=0) as executor_server:
        connection = post_without_waiting(
            port_of(executor_server),
            f"/run/{BLOCKING_TOOL}",
            {"args": {"pids_file": str(pids_file)}},
            {EXECUTOR_SECRET_HEADER: EXECUTOR_SECRET},
        )
        pids = worker_and_child(pids_file)

        # uvicorn cancels the request's task when this shutdown passes its timeout
        executor_server.should_exit = True

        assert run_has_ended(pids)
        connection.close()


def test_a_caller_leaving_the_mcp_endpoint_ends_the_worker(
    monkeypatch, one_slot, pids_file
):
    monkeypatch.setattr(mcp_server, "load_external_tools", lambda: TOOLS)
    mcp_app, session_manager = mcp_server.create_mcp_app(lambda: [], lambda _path: None)

    @asynccontextmanager
    async def run_session_manager(_app):
        async with session_manager.run():
            yield

    app = Starlette(
        lifespan=run_session_manager, routes=[Route(MCP_PATH, endpoint=mcp_app)]
    )
    with serving(executor.app) as executor_server:
        monkeypatch.setenv(
            EXECUTOR_URL_ENV, f"http://127.0.0.1:{port_of(executor_server)}"
        )
        with serving(app, lifespan="on") as mcp:
            connection = post_without_waiting(
                port_of(mcp),
                MCP_PATH,
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {
                        "name": BLOCKING_TOOL,
                        "arguments": {"pids_file": str(pids_file)},
                    },
                },
                {"Accept": "application/json, text/event-stream"},
            )
            pids = worker_and_child(pids_file)

            connection.close()

            assert run_has_ended(pids)


def test_a_viewer_leaving_the_chat_stream_closes_the_stream_from_sibyl(monkeypatch):
    run_started = Event()
    stream_closed = Event()

    class SibylStub(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson")
            self.end_headers()
            self.wfile.write(b'{"kind": "text", "content": "working"}\n')
            self.wfile.flush()
            run_started.set()
            # socket reads return nothing once the other end closes
            self.rfile.read()
            stream_closed.set()

        def log_message(self, *args):
            pass

    sibyl = ThreadingHTTPServer(("127.0.0.1", 0), SibylStub)
    Thread(target=sibyl.serve_forever, daemon=True).start()
    monkeypatch.setattr(server, "SIBYL_URL", f"http://127.0.0.1:{sibyl.server_port}")
    monkeypatch.delenv(SECRET_ENV, raising=False)

    with serving(server.app) as api:
        connection = post_without_waiting(
            port_of(api),
            "/chat/agui",
            {
                "threadId": "t1",
                "runId": "r1",
                "state": {},
                "messages": [{"id": "m1", "role": "user", "content": "hi"}],
                "tools": [],
                "context": [],
                "forwardedProps": {},
            },
        )
        assert run_started.wait(EVENTUALLY_SECONDS)

        connection.close()

        assert stream_closed.wait(EVENTUALLY_SECONDS)
    sibyl.shutdown()

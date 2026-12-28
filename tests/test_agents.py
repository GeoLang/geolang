# Tests for agents
"""The tool manifest and executor sibyl calls: geolang runs tools in-process."""
import json
import os
import subprocess
import sys
from pathlib import Path

from fastapi.testclient import TestClient

from src.agents import agent_manager
from src.agents.agent_manager import (
    approval_route_only,
    load_external_tools,
    superseded_by,
)
from src.api import server

client = TestClient(server.app)

# the manifest goes out with every model turn, so prose in a docstring or a
# Field description is paid for on each one. Roughly 10% over the size with
# raster_op, query_network, raster_values and satellite_images
MANIFEST_BYTE_CAP = 49_000


def test_manifest_covers_every_tool_module():
    manifest = client.get("/tools").json()["tools"]
    modules = {
        f.__name__ for f, _ in load_external_tools() if not approval_route_only(f)
    }

    assert {t["name"] for t in manifest} == modules
    for tool in manifest:
        assert tool["description"], f"{tool['name']} has no docstring"
        assert tool["parameters"]["type"] == "object"


def test_the_manifest_stays_under_the_byte_cap():
    size = len(json.dumps(server.tool_manifest()))

    assert size <= MANIFEST_BYTE_CAP, (
        f"the tool manifest is {size} bytes, over the {MANIFEST_BYTE_CAP} cap. "
        "Every model turn carries it, so trim a docstring or a Field description "
        "rather than raising the cap."
    )


def test_a_parameter_named_title_survives_schema_slimming():
    manifest = {t["name"]: t for t in server.tool_manifest()}

    assert "title" in manifest["plan_workflow"]["parameters"]["properties"]


def test_the_approval_route_is_the_one_tool_left_off_the_manifest():
    """It records the user pressing approve, so nothing the model can call has it."""
    left_off = {f.__name__ for f, _ in load_external_tools() if approval_route_only(f)}

    assert left_off == {"approve_workflow"}


def test_every_superseding_action_is_one_the_viewer_offers():
    """A tool names viewer actions from viewtopia, which this repo only sees
    through the eval's catalogue fixture."""
    catalogue = json.loads(
        (Path(__file__).resolve().parent.parent / "evals" / "viewer" / "catalogue.json").read_text()
    )
    offered = {entry["name"] for entry in catalogue}
    named = {
        action for func, _ in load_external_tools() for action in superseded_by(func)
    }

    assert named
    assert named <= offered, named - offered


def test_executor_runs_a_tool_and_returns_a_string():
    response = client.post("/tools/list_outputs", json={"args": {}})

    assert response.status_code == 200
    result = response.json()["result"]
    assert isinstance(result, str) and result
    assert not result.startswith("❌")


def test_unknown_tool_is_404():
    assert client.post("/tools/nonexistent", json={"args": {}}).status_code == 404


def test_a_viewer_action_called_as_a_tool_is_pointed_at_viewer_control():
    response = client.post("/tools/live.start", json={"args": {}})

    assert response.status_code == 404
    detail = response.json()["detail"]
    assert "viewer_control" in detail
    assert "name 'live.start'" in detail


def test_an_undotted_viewer_action_called_as_a_tool_is_pointed_at_viewer_control():
    response = client.post("/tools/find_feature", json={"args": {"query": "old brewery"}})

    assert response.status_code == 404
    detail = response.json()["detail"]
    assert "viewer_control" in detail
    assert "name 'find_feature'" in detail


def test_bad_args_come_back_as_a_tool_error():
    response = client.post("/tools/geocode_place", json={"args": {}})

    assert response.status_code == 200
    assert response.json()["result"].startswith("❌ Invalid arguments:")


FIRST_LOAD_BY_SEVERAL_THREADS = """
from threading import Barrier, Thread
from src.agents.agent_manager import load_external_tools

together = Barrier(5)
counts = []

def load():
    together.wait()
    counts.append(len(load_external_tools()))

threads = [Thread(target=load) for _ in range(5)]
for thread in threads:
    thread.start()
for thread in threads:
    thread.join()
print(*counts)
"""


def test_threads_that_load_the_tools_together_all_get_every_tool():
    # a process that has imported nothing yet, which this one no longer is
    answer = subprocess.run(
        [sys.executable, "-c", FIRST_LOAD_BY_SEVERAL_THREADS],
        capture_output=True,
        text=True,
        check=True,
        cwd=Path(__file__).parents[1],
    )

    assert answer.stdout.split() == [str(len(load_external_tools()))] * 5


def test_an_edited_tool_file_is_loaded_again(monkeypatch, tmp_path):
    tool_file = tmp_path / "probe.py"
    tool_file.write_text("")
    loads = []
    monkeypatch.setattr(agent_manager, "TOOLS_DIRECTORY", tmp_path)
    monkeypatch.setattr(agent_manager, "_loaded_tools", None)
    monkeypatch.setattr(
        agent_manager, "_load_from_disk", lambda: loads.append(True) or []
    )

    load_external_tools()
    load_external_tools()
    assert len(loads) == 1

    os.utime(tool_file, ns=(0, 0))
    load_external_tools()
    assert len(loads) == 2

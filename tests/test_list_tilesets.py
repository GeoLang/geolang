import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests

from src.agents.tools.list_tilesets import VIEWER_ACTION_BY_ASSET_TYPE, list_tilesets
from src.agents.tools.viewer_control import ViewerControlArgs, viewer_control

ASSET_ID = "6f1c2a7e-3b4d-4e5f-8a9b-0c1d2e3f4a5b"
VIEWER_CATALOGUE = json.loads(
    (Path(__file__).parent.parent / "evals/viewer/catalogue.json").read_text()
)


def serve_assets(monkeypatch, assets):
    def get(url, **kwargs):
        body = assets if url.endswith("/api/v1/assets") else []
        return SimpleNamespace(raise_for_status=lambda: None, json=lambda: body)

    monkeypatch.setattr(requests, "get", get)


def listed_line(monkeypatch, asset_type, status="ready", name="Riverside"):
    asset = {
        "id": ASSET_ID,
        "name": name,
        "asset_type": asset_type,
        "status": status,
    }
    serve_assets(monkeypatch, [asset])
    return next(line for line in list_tilesets().splitlines() if ASSET_ID in line)


@pytest.mark.parametrize("asset_type", ["pointcloud", "model", "vector"])
def test_a_3d_tileset_asset_is_shown_by_its_tileset_json(monkeypatch, asset_type):
    line = listed_line(monkeypatch, asset_type)

    assert f"data.add_tileset with url /tiles/v1/assets/{ASSET_ID}/tileset.json" in line


def test_an_imagery_asset_is_shown_by_its_xyz_tile_template(monkeypatch):
    line = listed_line(monkeypatch, "imagery")

    assert (
        "data.add_service with type xyz and url "
        f"/tiles/v1/assets/{ASSET_ID}/imagery/{{z}}/{{x}}/{{y}}.png"
    ) in line
    assert "tileset.json" not in line


def test_a_terrain_asset_is_shown_by_its_id(monkeypatch):
    line = listed_line(monkeypatch, "terrain")

    assert line.endswith(f"terrain.set_asset with asset_id {ASSET_ID}")
    assert "tileset.json" not in line


@pytest.mark.parametrize("name", ["Tower.ifc", "TOWER.IFC", "Tower.ifczip"])
def test_an_ifc_model_names_the_element_tool_and_viewer_actions(monkeypatch, name):
    line = listed_line(monkeypatch, "model", name=name)

    assert f"data.add_tileset with url /tiles/v1/assets/{ASSET_ID}/tileset.json" in line
    assert f"query_elements with asset_id {ASSET_ID}" in line
    for action in (
        "tileset.select_elements",
        "tileset.isolate_elements",
        "tileset.hide_elements",
        "tileset.section",
    ):
        assert action in line


@pytest.mark.parametrize(
    "asset_type, name", [("model", "Tower.glb"), ("vector", "Tower.ifc")]
)
def test_other_assets_do_not_name_the_element_tool(monkeypatch, asset_type, name):
    line = listed_line(monkeypatch, asset_type, name=name)

    assert "query_elements" not in line


def test_an_asset_type_no_viewer_action_shows_gets_no_url(monkeypatch):
    line = listed_line(monkeypatch, "hologram")

    assert line.endswith("no viewer action shows a hologram asset")
    assert "/tiles/" not in line


def action_and_arguments(line):
    _, _, shown_by = line.partition(" → ")
    name, _, arguments = shown_by.partition(" with ")
    return name, dict(argument.split(" ", 1) for argument in arguments.split(" and "))


@pytest.mark.parametrize("asset_type", VIEWER_ACTION_BY_ASSET_TYPE)
def test_the_action_a_line_names_passes_viewer_control_and_reaches_the_viewer(
    monkeypatch, asset_type
):
    name, arguments = action_and_arguments(listed_line(monkeypatch, asset_type))
    required = next(
        entry["parameters"]["required"]
        for entry in VIEWER_CATALOGUE
        if entry["name"] == name
    )

    assert set(required) <= set(arguments)
    validated = ViewerControlArgs(action="run", name=name, **arguments)
    command = viewer_control(**validated.model_dump(exclude_unset=True))
    assert json.loads(command.partition(":")[2])["params"] == {"name": name, "args": arguments}


@pytest.mark.parametrize("status", ["uploading", "tiling", "error"])
@pytest.mark.parametrize("asset_type", VIEWER_ACTION_BY_ASSET_TYPE)
def test_a_row_that_is_not_ready_names_no_action(monkeypatch, asset_type, status):
    line = listed_line(monkeypatch, asset_type, status)

    assert line.endswith("no viewer action shows it until its status is ready")
    assert "data.add" not in line
    assert "terrain.set_asset" not in line
    assert "/tiles/" not in line

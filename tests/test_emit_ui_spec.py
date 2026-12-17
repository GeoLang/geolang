"""Bad layer input and missing files come back as actionable errors, because
models retry-loop on silent no-ops (observed with grok). A call that gives no
layers at all is the exception: it emits an empty map with a note, because
grok looped on that error too and the run was aborted with no map at all."""

import json
import pathlib

import geopandas as gpd
import pytest
from shapely.geometry import Point

from src.agents.tools.a2ui import emit_ui_spec
from src.core import utils


@pytest.fixture
def outputs(tmp_path, monkeypatch):
    # the tree dirs are read once at import, so the env var alone misses them
    monkeypatch.setenv("TOOL_EXEC_DIR", str(tmp_path))
    monkeypatch.setattr(utils, "EXEC_DIR", str(tmp_path))
    monkeypatch.setattr(utils, "OUTPUTS_ROOT", str(tmp_path / "outputs"))
    monkeypatch.setattr(utils, "USER_DATA_ROOT", tmp_path / "user_data")
    # the caller's own directory, which is where a layer of theirs is looked up
    out = pathlib.Path(utils.caller_outputs_dir())
    # a real layer, since a shade_by column is looked up in it
    gpd.GeoDataFrame(
        {"gap_score": [0.4], "NAME": ["Lisbon"]},
        geometry=[Point(-9.15, 38.74)],
        crs="EPSG:4326",
    ).to_file(out / "buffer.gpkg", driver="GPKG")
    return out


def spec_of(result: str) -> dict:
    assert result.startswith("__UI_SPEC__:"), result
    return json.loads(result.split("__UI_SPEC__:", 1)[1])


def test_pipe_format_still_works(outputs):
    res = emit_ui_spec("map", center_lon=1.0, center_lat=2.0,
                       layers="Buffer|outputs/buffer.gpkg|#ff6b35")
    spec = spec_of(res)
    assert spec["layers"] == [{"name": "Buffer", "file": "outputs/buffer.gpkg", "color": "#ff6b35"}]


def test_json_array_accepted(outputs):
    res = emit_ui_spec("map", layers='[{"name": "Buffer", "file": "outputs/buffer.gpkg"}]')
    spec = spec_of(res)
    assert spec["layers"][0]["file"] == "outputs/buffer.gpkg"
    assert spec["layers"][0]["color"] == "#3388ff"


def test_unparseable_layers_is_an_error(outputs):
    res = emit_ui_spec("map", layers="buffer.gpkg and also the boundary")
    assert res.startswith("ERROR")
    assert "name|file|color" in res


def test_no_layers_takes_the_layers_just_written(outputs):
    (outputs / "cafes_1km.gpkg").write_bytes(b"stub")
    res = emit_ui_spec("map", center_lon=-9.15, center_lat=38.74)
    spec = spec_of(res)
    assert [layer["file"] for layer in spec["layers"]] == [
        "outputs/buffer.gpkg",
        "outputs/cafes_1km.gpkg",
    ]
    assert spec["layers"][0]["name"] == "buffer"
    assert spec["layers"][0]["color"] != spec["layers"][1]["color"]
    assert spec["center"] == [-9.15, 38.74]


def test_no_layers_and_nothing_recent_emits_an_empty_map(outputs):
    import os
    import time

    from src.agents.tools import a2ui

    stale = time.time() - a2ui.RECENT_LAYER_WINDOW_SECONDS - 1
    os.utime(outputs / "buffer.gpkg", (stale, stale))
    res = emit_ui_spec("map", center_lon=-9.15, center_lat=38.74)
    assert not res.startswith("ERROR")
    note, marker, payload = res.partition("__UI_SPEC__:")
    assert marker, res
    spec = json.loads(payload)
    assert spec["layers"] == []
    assert spec["center"] == [-9.15, 38.74]
    assert "empty map" in note


def test_shade_by_rides_on_a_fourth_part(outputs):
    res = emit_ui_spec("map", layers="Gaps|outputs/buffer.gpkg|#ff6b35|gap_score")
    layer = spec_of(res)["layers"][0]
    assert layer["shade_by"] == "gap_score"
    assert layer["color"] == "#ff6b35"


def test_shade_by_survives_an_empty_color(outputs):
    res = emit_ui_spec("map", layers="Gaps|outputs/buffer.gpkg||gap_score")
    layer = spec_of(res)["layers"][0]
    assert layer["shade_by"] == "gap_score"
    assert layer["color"] == "#3388ff"


def test_shade_by_accepted_in_json_array(outputs):
    res = emit_ui_spec(
        "map",
        layers='[{"name": "Gaps", "file": "outputs/buffer.gpkg", "shade_by": "gap_score"}]',
    )
    assert spec_of(res)["layers"][0]["shade_by"] == "gap_score"


def test_prose_instead_of_a_column_is_an_error(outputs):
    res = emit_ui_spec("map", layers="Gaps|outputs/buffer.gpkg|#ff6b35|the gap score column")
    assert res.startswith("ERROR")
    assert "the gap score column" in res
    assert "gap_score" in res


def test_missing_file_is_an_error(outputs):
    res = emit_ui_spec("map", layers="Ghost|outputs/nope.gpkg")
    assert res.startswith("ERROR")
    assert "nope.gpkg" in res
    assert "list_outputs" in res


def test_a_shade_by_column_the_file_lacks_is_an_error(outputs):
    res = emit_ui_spec("map", layers="Countries|outputs/buffer.gpkg|#ff6b35|POP_EST")
    assert res.startswith("ERROR")
    assert "POP_EST" in res
    # the columns it does have, so the model can pick one
    assert "gap_score, NAME" in res


def test_an_image_is_looked_up_before_it_is_sent(outputs):
    missing = emit_ui_spec("image", image_path="outputs/heat.png", title="Density")
    assert missing.startswith("ERROR")
    assert "outputs/heat.png" in missing
    assert emit_ui_spec("image").startswith("ERROR")

    (outputs / "heat.png").write_bytes(b"png")
    found = emit_ui_spec("image", image_path="outputs/heat.png", title="Density")
    assert spec_of(found) == {"type": "image", "path": "outputs/heat.png", "title": "Density"}


def test_a_table_without_rows_is_an_error(outputs):
    assert emit_ui_spec("table", columns="Name;Score").startswith("ERROR")
    assert emit_ui_spec("table", rows="London|85").startswith("ERROR")
    table = spec_of(emit_ui_spec("table", columns="Name;Score", rows="London|85||Paris|72"))
    assert table["rows"] == [["London", "85"], ["Paris", "72"]]

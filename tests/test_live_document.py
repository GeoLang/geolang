"""A tool result's map effects, landing in a live agora document.

The document side is a real websocket server in the test process, the same fake
the agora client's own tests use, so what is asserted is the frames a viewer
would receive rather than a mock's call log.

The layer entries and the viewport are the viewer's contract: the numbers and
key names below are the ones viewtopia reads, so a drift there fails here.
"""

import asyncio
import json
import os
import time

import jwt
import pytest
import respx
from websockets.asyncio.server import serve

from src.api import live_document
from src.core import agora, utils
from src.core.auth import SECRET_ENV, TOOL_SCOPE_CLAIM, TOOL_TOKEN_USE, TOOL_TOKEN_USE_CLAIM
from src.core.tool_executor import AGORA_WRITE_SCOPE
from tests.test_agora import PEERS, SNAPSHOT, FakeAgora
from tests.test_route_auth import SECRET, mint

DOCUMENT_ID = "0f8b1c2d-3e4f-4a5b-8c7d-9e0f1a2b3c4d"
OTHER_DOCUMENT = "11111111-2222-4333-8444-555555555555"
LINK_TOKEN = "kXv3-2_QeR9tYuI0pAsDfg"

POINT = {
    "type": "FeatureCollection",
    "features": [
        {
            "type": "Feature",
            "properties": {"name": "depot"},
            "geometry": {"type": "Point", "coordinates": [1.0, 2.0]},
        }
    ],
}


def ui_spec(*files) -> str:
    layers = [
        {"name": file.split(".")[0].title(), "file": file, "color": "#3388ff"}
        for file in files
    ]
    return "Done. __UI_SPEC__:" + json.dumps({"type": "map", "layers": layers})


def viewer_command(name="camera.fly_to", **args) -> str:
    """A run of one catalogue action, the only shape viewer_control emits."""
    return "__VIEWER_CMD__:" + json.dumps(
        {"action": "run", "params": {"name": name, "args": args}}
    )


def reader(**files):
    """A layer reader over a fixed set of names, standing in for the file tree."""

    def read(name):
        return files.get(name)

    return read


@pytest.fixture
def caller(monkeypatch):
    """A live platform token, and the secret that makes it one."""
    monkeypatch.setenv(SECRET_ENV, SECRET)
    return mint(sub="u1", name="Ada")


def publish(fake, result, monkeypatch, read=None, binding=DOCUMENT_ID, token=None):
    """Run `result` through the bridge against `fake`, and answer with its note."""

    async def main():
        async with serve(fake.handle, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            monkeypatch.setenv(agora.AGORA_URL_ENV, f"http://127.0.0.1:{port}")
            with respx.mock(base_url=f"http://127.0.0.1:{port}", assert_all_called=False) as mock:
                mock.put(url__startswith="http://").respond(204)
                tool_name = "viewer_control" if result.startswith("__VIEWER_CMD__:") else "emit_ui_spec"
                note = await live_document.publish(
                    binding, token, tool_name, result, read or reader()
                )
            # presence has no ack, so give the server a turn to read it
            await asyncio.sleep(0.05)
            return note

    return asyncio.run(main())


def operations(fake) -> list:
    """The (key, value) pairs the fake was sent, batches flattened."""
    pairs = []
    for frame in fake.received:
        if frame["type"] == "op":
            pairs.append((frame["key"], frame["value"]))
        elif frame["type"] == "batch":
            pairs.extend((op["key"], op["value"]) for op in frame["ops"])
    return pairs


def presence(fake) -> list:
    return [frame for frame in fake.received if frame["type"] == "presence"]


# ── the binding header ───────────────────────────────────────────────────


def test_no_header_is_no_document():
    assert live_document.document_binding({}) is None
    assert live_document.document_binding({live_document.DOCUMENT_HEADER: " "}) is None


def test_the_header_carries_the_binding():
    headers = {live_document.DOCUMENT_HEADER: f" {DOCUMENT_ID} "}

    assert live_document.document_binding(headers) == DOCUMENT_ID


def test_a_document_id_and_a_link_token_are_told_apart():
    assert live_document.document_id_of(DOCUMENT_ID) == DOCUMENT_ID
    assert live_document.document_id_of(LINK_TOKEN) is None


def test_a_result_with_no_map_effects_never_connects(caller, monkeypatch):
    fake = FakeAgora()

    note = publish(fake, "Nothing to draw here.", monkeypatch, token=caller)

    assert note is None
    assert fake.received == []


# ── layers ───────────────────────────────────────────────────────────────


def test_a_ui_spec_layer_becomes_an_entry_the_viewer_can_draw(caller, monkeypatch):
    fake = FakeAgora()

    note = publish(
        fake,
        ui_spec("depots.gpkg"),
        monkeypatch,
        read=reader(**{"depots.gpkg": POINT}),
        token=caller,
    )

    (key, entry), = operations(fake)
    layer_id = live_document.layer_id_for("depots.gpkg")
    assert key == f"layers/{layer_id}"
    assert entry == {
        "layerId": layer_id,
        "name": "Depots",
        "type": "geojson",
        "visible": True,
        "opacity": 1,
        "order": "V",
        "styleOverrides": {"color": "#3388ff"},
        "source": {"kind": "geojson", "geojson": POINT},
    }
    assert note == "Live document: 1 layer published."


def test_a_layer_with_no_colour_carries_no_overrides(caller, monkeypatch):
    fake = FakeAgora()
    spec = json.dumps(
        {"type": "map", "layers": [{"name": "Depots", "file": "depots.gpkg"}]}
    )

    publish(
        fake,
        "__UI_SPEC__:" + spec,
        monkeypatch,
        read=reader(**{"depots.gpkg": POINT}),
        token=caller,
    )

    (_, entry), = operations(fake)
    assert "styleOverrides" not in entry


def test_a_layer_id_is_the_same_however_the_file_was_named():
    """The model writes the same file three ways, and it is one layer."""
    first = live_document.layer_id_for("outputs/roads.gpkg")

    assert live_document.layer_id_for("roads.gpkg") == first
    assert live_document.layer_id_for("roads") == first
    assert live_document.layer_id_for("other.gpkg") != first


def test_a_new_layer_is_ordered_after_the_ones_already_there(caller, monkeypatch):
    existing = {
        "someone-elses": {"layerId": "someone-elses", "name": "Base", "order": "V"}
    }
    fake = FakeAgora(snapshot={**SNAPSHOT, "state": {"layers": existing}})

    publish(
        fake,
        ui_spec("depots.gpkg"),
        monkeypatch,
        read=reader(**{"depots.gpkg": POINT}),
        token=caller,
    )

    (_, entry), = operations(fake)
    assert entry["order"] > "V"


def test_two_new_layers_keep_their_ui_spec_order(caller, monkeypatch):
    fake = FakeAgora()

    publish(
        fake,
        ui_spec("first.gpkg", "second.gpkg"),
        monkeypatch,
        read=reader(**{"first.gpkg": POINT, "second.gpkg": POINT}),
        token=caller,
    )

    orders = [entry["order"] for _, entry in operations(fake)]
    assert orders[0] < orders[1]


def test_rewriting_a_layer_keeps_what_the_document_says_about_it(caller, monkeypatch):
    """A member hid it and renamed it, and new features must not undo that."""
    layer_id = live_document.layer_id_for("depots.gpkg")
    existing = {
        layer_id: {
            "layerId": layer_id,
            "name": "Renamed by a member",
            "type": "geojson",
            "visible": False,
            "opacity": 0.5,
            "order": "b",
            "styleOverrides": {"style": {"opacity": 0.2}},
        }
    }
    fake = FakeAgora(snapshot={**SNAPSHOT, "state": {"layers": existing}})

    publish(
        fake,
        ui_spec("depots.gpkg"),
        monkeypatch,
        read=reader(**{"depots.gpkg": POINT}),
        token=caller,
    )

    (_, entry), = operations(fake)
    assert entry["name"] == "Renamed by a member"
    assert entry["visible"] is False
    assert entry["opacity"] == 0.5
    assert entry["order"] == "b"
    # the ui_spec colour does not overwrite a member's own styling
    assert entry["styleOverrides"] == {"style": {"opacity": 0.2}}
    assert entry["source"]["geojson"] == POINT


@pytest.mark.parametrize(("filler_rows", "source_kind"), [(0, "geojson"), (300, "url")])
def test_a_layer_entry_names_the_datasets_and_credits_of_its_features(
    caller, monkeypatch, tmp_path, filler_rows, source_kind
):
    monkeypatch.setattr(utils, "LIVE_DATA_DIR", tmp_path / "live_data")
    collection = big_feature_collection(filler_rows)
    for credit, dataset in (("City\nSurvey", "d-1\nd-2"), ("City", "d-1"), (None, None)):
        properties = {"ptolemy_attribution": credit, "ptolemy_dataset_id": dataset}
        collection["features"].append({**POINT["features"][0], "properties": properties})
    collection["features"].append({**POINT["features"][0], "properties": None})
    fake = FakeAgora()

    publish(
        fake,
        ui_spec("joined.gpkg"),
        monkeypatch,
        read=reader(**{"joined.gpkg": collection}),
        token=caller,
    )

    (_, entry), = operations(fake)
    assert entry["source"]["kind"] == source_kind
    assert entry["datasetIds"] == ["d-1", "d-2"]
    assert entry["attribution"] == "City\nSurvey"


def test_a_missing_file_is_reported_and_the_others_still_go(caller, monkeypatch):
    fake = FakeAgora()

    note = publish(
        fake,
        ui_spec("gone.gpkg", "depots.gpkg"),
        monkeypatch,
        read=reader(**{"depots.gpkg": POINT}),
        token=caller,
    )

    assert len(operations(fake)) == 1
    assert note == "Live document: 1 layer published. gone.gpkg was not found."


def test_an_unreadable_file_does_not_reach_the_document(caller, monkeypatch):
    def read(name):
        raise ValueError(f"/absolute/path/{name} is not a vector file")

    fake = FakeAgora()

    note = publish(fake, ui_spec("junk.gpkg"), monkeypatch, read=read, token=caller)

    assert fake.received == []
    assert note == "Live document: nothing to publish. junk.gpkg could not be read."
    # the reader quotes the absolute path, which maps out the container
    assert "/absolute/path" not in note


# ── layer data too large to carry ────────────────────────────────────────


def big_feature_collection(features: int) -> dict:
    return {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "properties": {"name": f"site {index}", "note": "x" * 200},
                "geometry": {"type": "Point", "coordinates": [1.0, 2.0]},
            }
            for index in range(features)
        ],
    }


def test_a_layer_over_the_inline_limit_travels_as_a_url(caller, monkeypatch, tmp_path):
    monkeypatch.setattr(utils, "LIVE_DATA_DIR", tmp_path / "live_data")
    monkeypatch.setenv(live_document.PUBLIC_URL_ENV, "/agent")
    collection = big_feature_collection(300)
    fake = FakeAgora()

    publish(
        fake,
        ui_spec("big.gpkg"),
        monkeypatch,
        read=reader(**{"big.gpkg": collection}),
        token=caller,
    )

    (_, entry), = operations(fake)
    assert entry["source"]["kind"] == "url"
    assert entry["source"]["format"] == "geojson"
    assert agora.value_bytes(entry) < live_document.MAXIMUM_INLINE_SOURCE_BYTES

    token = entry["source"]["url"].rsplit("/", 1)[1]
    assert entry["source"]["url"] == f"/agent/live-data/{token}"
    written = (tmp_path / "live_data" / f"{token}.geojson").read_text()
    assert json.loads(written) == collection


def test_a_published_url_names_a_token_nobody_could_guess(caller, monkeypatch, tmp_path):
    monkeypatch.setattr(utils, "LIVE_DATA_DIR", tmp_path / "live_data")
    urls = set()
    for _ in range(3):
        fake = FakeAgora()
        publish(
            fake,
            ui_spec("big.gpkg"),
            monkeypatch,
            read=reader(**{"big.gpkg": big_feature_collection(300)}),
            token=caller,
        )
        (_, entry), = operations(fake)
        urls.add(entry["source"]["url"])

    # the same features every time, and never the same url: the token is minted,
    # not derived from anything a stranger could reconstruct
    assert len(urls) == 3
    for url in urls:
        assert live_document.LIVE_DATA_TOKEN_PATTERN.fullmatch(url.rsplit("/", 1)[1])


def test_a_layer_too_large_to_publish_is_left_out(caller, monkeypatch, tmp_path):
    monkeypatch.setattr(utils, "LIVE_DATA_DIR", tmp_path / "live_data")
    monkeypatch.setattr(live_document, "MAXIMUM_PUBLISHED_LAYER_BYTES", 1024)
    fake = FakeAgora()

    note = publish(
        fake,
        ui_spec("big.gpkg"),
        monkeypatch,
        read=reader(**{"big.gpkg": big_feature_collection(300)}),
        token=caller,
    )

    assert fake.received == []
    assert note == "Live document: nothing to publish. big.gpkg is too large to publish."
    assert not (tmp_path / "live_data").exists()


# ── pruning what a replaced layer leaves behind ──────────────────────────


def published_file(directory, token, text="{}"):
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"{token}.geojson").write_text(text)
    return directory / f"{token}.geojson"


def entry_with_url(url, layer_id):
    return {
        layer_id: {
            "layerId": layer_id,
            "name": "Depots",
            "type": "geojson",
            "visible": True,
            "opacity": 1,
            "order": "V",
            "source": {"kind": "url", "url": url, "format": "geojson"},
        }
    }


OLD_TOKEN = "TAtDU_iGhkTfZlYyEezXgw0LrfjTKzL8hYbG1SUdWHo"


@pytest.fixture
def live_data(monkeypatch, tmp_path):
    """A throwaway published-layer directory, and the url prefix that names it."""
    directory = tmp_path / "live_data"
    monkeypatch.setattr(utils, "LIVE_DATA_DIR", directory)
    monkeypatch.setenv(live_document.PUBLIC_URL_ENV, "/agent")
    return directory


def test_replacing_a_url_layer_deletes_the_file_it_leaves_behind(
    caller, monkeypatch, live_data
):
    layer_id = live_document.layer_id_for("depots.gpkg")
    old = published_file(live_data, OLD_TOKEN)
    fake = FakeAgora(
        snapshot={
            **SNAPSHOT,
            "state": {
                "layers": entry_with_url(f"/agent/live-data/{OLD_TOKEN}", layer_id)
            },
        }
    )

    publish(
        fake,
        ui_spec("depots.gpkg"),
        monkeypatch,
        read=reader(**{"depots.gpkg": big_feature_collection(300)}),
        token=caller,
    )

    (_, entry), = operations(fake)
    new = entry["source"]["url"].rsplit("/", 1)[1]
    assert not old.exists()
    assert (live_data / f"{new}.geojson").exists()


def test_a_layer_that_shrinks_back_inline_still_prunes(caller, monkeypatch, live_data):
    """The replacement carries its own features, and the old file is still dead."""
    layer_id = live_document.layer_id_for("depots.gpkg")
    old = published_file(live_data, OLD_TOKEN)
    fake = FakeAgora(
        snapshot={
            **SNAPSHOT,
            "state": {
                "layers": entry_with_url(f"/agent/live-data/{OLD_TOKEN}", layer_id)
            },
        }
    )

    publish(
        fake,
        ui_spec("depots.gpkg"),
        monkeypatch,
        read=reader(**{"depots.gpkg": POINT}),
        token=caller,
    )

    (_, entry), = operations(fake)
    assert entry["source"]["kind"] == "geojson"
    assert not old.exists()


def test_a_url_this_service_did_not_publish_is_left_alone(caller, monkeypatch, live_data):
    """A member can point a layer anywhere, and nothing there is ours to delete."""
    layer_id = live_document.layer_id_for("depots.gpkg")
    ours = published_file(live_data, OLD_TOKEN)
    for url in (
        f"https://elsewhere.example.com/live-data/{OLD_TOKEN}",
        f"/other/live-data/{OLD_TOKEN}",
        "/agent/live-data/short",
        f"/agent/live-data/{OLD_TOKEN}/../{OLD_TOKEN}",
    ):
        fake = FakeAgora(
            snapshot={**SNAPSHOT, "state": {"layers": entry_with_url(url, layer_id)}}
        )

        publish(
            fake,
            ui_spec("depots.gpkg"),
            monkeypatch,
            read=reader(**{"depots.gpkg": POINT}),
            token=caller,
        )

        assert ours.exists(), url


def test_a_refused_write_prunes_nothing(caller, monkeypatch, live_data):
    layer_id = live_document.layer_id_for("depots.gpkg")
    old = published_file(live_data, OLD_TOKEN)
    fake = FakeAgora(
        error="document state limit reached",
        snapshot={
            **SNAPSHOT,
            "state": {
                "layers": entry_with_url(f"/agent/live-data/{OLD_TOKEN}", layer_id)
            },
        },
    )

    publish(
        fake,
        ui_spec("depots.gpkg"),
        monkeypatch,
        read=reader(**{"depots.gpkg": POINT}),
        token=caller,
    )

    # the entry still names it, so the file has to outlive the failed write
    assert old.exists()


def test_a_file_already_gone_does_not_fail_the_publish(caller, monkeypatch, live_data):
    layer_id = live_document.layer_id_for("depots.gpkg")
    fake = FakeAgora(
        snapshot={
            **SNAPSHOT,
            "state": {
                "layers": entry_with_url(f"/agent/live-data/{OLD_TOKEN}", layer_id)
            },
        }
    )

    note = publish(
        fake,
        ui_spec("depots.gpkg"),
        monkeypatch,
        read=reader(**{"depots.gpkg": POINT}),
        token=caller,
    )

    assert note == "Live document: 1 layer published."


def test_pruning_never_leaves_the_published_directory(live_data, tmp_path):
    outside = tmp_path / "secret.geojson"
    outside.write_text("do not delete me")
    published_file(live_data, OLD_TOKEN)
    (live_data / "escape.geojson").symlink_to(outside)

    live_document.prune_layer_data(["../secret", "escape", f"{OLD_TOKEN}.geojson"])

    assert outside.exists()
    assert (live_data / f"{OLD_TOKEN}.geojson").exists()


# ── tagging a published file, and clearing it when its layer goes ────────


OLD_ENOUGH = live_document.UNREFERENCED_AGE_SECONDS + 60
UNUSED_TOO_LONG = live_document.MAXIMUM_UNUSED_AGE_SECONDS + 60
OTHER_TOKEN = "9ZKq4mBc7XdWnRtYuIoPaSdFgHjKlZxCvBnMqWeRtYu"


def tagged_file(directory, token, document, subject=None, age_seconds=0):
    """A published file as `store_layer_data` leaves it, optionally backdated."""
    directory.mkdir(parents=True, exist_ok=True)
    data = directory / f"{token}{live_document.LAYER_DATA_SUFFIX}"
    data.write_text('{"type":"FeatureCollection","features":[]}')
    tag = directory / f"{token}{live_document.LAYER_TAG_SUFFIX}"
    payload = {"document": document}
    if subject:
        payload["subject"] = subject
    tag.write_text(json.dumps(payload))
    if age_seconds:
        when = time.time() - age_seconds
        os.utime(data, (when, when))
        os.utime(tag, (when, when))
    return data, tag


def url_of(token):
    return f"/agent/live-data/{token}"


class ManyDocuments:
    """A fake agora serving several documents, each with its own answer.

    A document maps to the layers it holds, or to the reason it refuses a join.
    """

    def __init__(self, documents):
        self.documents = documents
        self.joined = []
        self.received = []
        self.authorization = None

    async def handle(self, connection):
        self.authorization = connection.request.headers.get("authorization")
        document_id = connection.request.path.split("doc=")[1]
        self.joined.append(document_id)
        answer = self.documents.get(document_id, {})
        if isinstance(answer, str):
            await connection.send(json.dumps({"type": "error", "reason": answer}))
            return
        await connection.send(json.dumps({**SNAPSHOT, "state": {"layers": answer}}))
        await connection.send(json.dumps(PEERS))
        async for raw in connection:
            frame = json.loads(raw)
            self.received.append(frame)
            if frame["type"] == "presence":
                continue
            await connection.send(
                json.dumps({"type": "ack", "clientSeq": frame["clientSeq"], "seq": 8})
            )


def layer_holding(token, layer_id="held"):
    return {
        layer_id: {
            "layerId": layer_id,
            "name": "Held",
            "order": "V",
            "source": {"kind": "url", "url": url_of(token), "format": "geojson"},
        }
    }


def test_a_published_file_is_tagged_with_its_document(caller, monkeypatch, live_data):
    fake = FakeAgora()

    publish(
        fake,
        ui_spec("big.gpkg"),
        monkeypatch,
        read=reader(**{"big.gpkg": big_feature_collection(300)}),
        token=caller,
    )

    (_, entry), = operations(fake)
    token = entry["source"]["url"].rsplit("/", 1)[1]
    tag = json.loads((live_data / f"{token}.json").read_text())
    assert tag == {"document": DOCUMENT_ID, "subject": "agent:u1"}


def test_a_share_link_tags_the_document_but_never_the_link(monkeypatch, live_data):
    """agora keeps share tokens hashed, so ours must not sit in a file."""
    fake = FakeAgora()

    async def main():
        async with serve(fake.handle, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            base = f"http://127.0.0.1:{port}"
            monkeypatch.setenv(agora.AGORA_URL_ENV, base)
            with respx.mock(base_url=base, assert_all_called=False) as mock:
                mock.get(f"/links/{LINK_TOKEN}").respond(
                    200,
                    json={
                        "doc": DOCUMENT_ID,
                        "role": "edit",
                        "sessionToken": "session.jwt",
                    },
                )
                await live_document.publish(
                    LINK_TOKEN,
                    None,
                    "emit_ui_spec",
                    ui_spec("big.gpkg"),
                    reader(**{"big.gpkg": big_feature_collection(300)}),
                )

    asyncio.run(main())

    (_, entry), = operations(fake)
    token = entry["source"]["url"].rsplit("/", 1)[1]
    written = (live_data / f"{token}.json").read_text()
    assert json.loads(written) == {"document": DOCUMENT_ID}
    assert LINK_TOKEN not in written
    assert "session.jwt" not in written


def test_a_layer_a_member_deleted_is_swept_on_the_next_publish(
    caller, monkeypatch, live_data
):
    """The document no longer names the file, so the next publish clears it."""
    data, tag = tagged_file(
        live_data, OLD_TOKEN, DOCUMENT_ID, "agent:u1", age_seconds=OLD_ENOUGH
    )
    fake = FakeAgora()

    publish(fake, viewer_command(lon=2.35, lat=48.85), monkeypatch, token=caller)

    assert not data.exists()
    assert not tag.exists()


def test_a_file_the_document_still_names_survives_the_sweep(
    caller, monkeypatch, live_data
):
    data, _ = tagged_file(
        live_data, OLD_TOKEN, DOCUMENT_ID, "agent:u1", age_seconds=OLD_ENOUGH
    )
    fake = FakeAgora(
        snapshot={**SNAPSHOT, "state": {"layers": layer_holding(OLD_TOKEN)}}
    )

    publish(fake, viewer_command(lon=2.35, lat=48.85), monkeypatch, token=caller)

    assert data.exists()


def test_a_young_unreferenced_file_is_left_alone(caller, monkeypatch, live_data):
    """A publish happening right now has not had its own operation acked yet."""
    data, _ = tagged_file(live_data, OLD_TOKEN, DOCUMENT_ID, "agent:u1")
    fake = FakeAgora()

    publish(fake, viewer_command(lon=2.35, lat=48.85), monkeypatch, token=caller)

    assert data.exists()


def test_a_file_with_no_tag_is_never_swept_by_document(caller, monkeypatch, live_data):
    """Nothing says which document it belongs to, so nothing may conclude it died."""
    live_data.mkdir(parents=True, exist_ok=True)
    orphan = live_data / f"{OLD_TOKEN}.geojson"
    orphan.write_text("{}")
    when = time.time() - OLD_ENOUGH
    os.utime(orphan, (when, when))
    fake = FakeAgora()

    publish(fake, viewer_command(lon=2.35, lat=48.85), monkeypatch, token=caller)

    assert orphan.exists()


def test_an_unreadable_tag_makes_its_file_untouchable(live_data):
    tagged_file(live_data, OLD_TOKEN, DOCUMENT_ID, "agent:u1")
    (live_data / f"{OLD_TOKEN}.json").write_text("not json at all")

    assert live_document.published_layers() == []


def test_a_tag_naming_anything_but_our_agent_offers_no_identity(live_data):
    """A tampered tag must not make us mint a token for someone else."""
    tagged_file(live_data, OLD_TOKEN, DOCUMENT_ID, subject="u1")

    (published,) = live_document.published_layers()
    assert published.subject is None


# ── sweeping the documents this publish did not touch ────────────────────


def test_a_document_that_is_gone_loses_its_files(caller, monkeypatch, live_data):
    data, tag = tagged_file(
        live_data, OLD_TOKEN, OTHER_DOCUMENT, "agent:u1", age_seconds=OLD_ENOUGH
    )
    fake = ManyDocuments(
        {DOCUMENT_ID: {}, OTHER_DOCUMENT: live_document.DOCUMENT_GONE_REASON}
    )

    publish(fake, viewer_command(lon=2.35, lat=48.85), monkeypatch, token=caller)

    assert fake.joined == [DOCUMENT_ID, OTHER_DOCUMENT]
    assert not data.exists()
    assert not tag.exists()


def test_a_live_document_keeps_what_it_references_and_loses_what_it_dropped(
    caller, monkeypatch, live_data
):
    kept, _ = tagged_file(
        live_data, OLD_TOKEN, OTHER_DOCUMENT, "agent:u1", age_seconds=OLD_ENOUGH
    )
    dropped, _ = tagged_file(
        live_data, OTHER_TOKEN, OTHER_DOCUMENT, "agent:u1", age_seconds=OLD_ENOUGH
    )
    fake = ManyDocuments(
        {DOCUMENT_ID: {}, OTHER_DOCUMENT: layer_holding(OLD_TOKEN)}
    )

    publish(fake, viewer_command(lon=2.35, lat=48.85), monkeypatch, token=caller)

    assert kept.exists()
    assert not dropped.exists()


def test_any_other_refusal_keeps_every_file(caller, monkeypatch, live_data):
    """A reworded refusal must stop the sweep, not empty a live document."""
    for reason in ("document has too many peers", "database error", "not found"):
        data, tag = tagged_file(
            live_data, OLD_TOKEN, OTHER_DOCUMENT, "agent:u1", age_seconds=OLD_ENOUGH
        )
        fake = ManyDocuments({DOCUMENT_ID: {}, OTHER_DOCUMENT: reason})

        publish(fake, viewer_command(lon=2.35, lat=48.85), monkeypatch, token=caller)

        assert data.exists(), reason
        assert tag.exists(), reason


def test_a_rejoin_refused_at_the_gate_keeps_every_file(caller, monkeypatch, live_data):
    """What a deleted document really answers, since its members cascade away.

    agora refuses the upgrade itself with a 403, which is also what a member
    removal looks like, so nothing may read it as the document having died.
    """

    class RefusingUpgrade(ManyDocuments):
        async def handle(self, connection):
            document_id = connection.request.path.split("doc=")[1]
            self.joined.append(document_id)
            if document_id == OTHER_DOCUMENT:
                await connection.close(code=1008, reason="not a member")
                return
            await super().handle(connection)

    data, tag = tagged_file(
        live_data, OLD_TOKEN, OTHER_DOCUMENT, "agent:u1", age_seconds=OLD_ENOUGH
    )
    fake = RefusingUpgrade({DOCUMENT_ID: {}})

    publish(fake, viewer_command(lon=2.35, lat=48.85), monkeypatch, token=caller)

    assert OTHER_DOCUMENT in fake.joined
    assert data.exists()
    assert tag.exists()


def test_a_document_with_no_stored_subject_is_never_rejoined(
    caller, monkeypatch, live_data
):
    """A share link published it, and we hold no identity to go back with."""
    data, _ = tagged_file(
        live_data, OLD_TOKEN, OTHER_DOCUMENT, age_seconds=OLD_ENOUGH
    )
    fake = ManyDocuments(
        {DOCUMENT_ID: {}, OTHER_DOCUMENT: live_document.DOCUMENT_GONE_REASON}
    )

    publish(fake, viewer_command(lon=2.35, lat=48.85), monkeypatch, token=caller)

    assert fake.joined == [DOCUMENT_ID]
    assert data.exists()


def test_a_document_holding_one_recent_file_is_left_for_later(
    caller, monkeypatch, live_data
):
    tagged_file(live_data, OLD_TOKEN, OTHER_DOCUMENT, "agent:u1", age_seconds=OLD_ENOUGH)
    tagged_file(live_data, OTHER_TOKEN, OTHER_DOCUMENT, "agent:u1")
    fake = ManyDocuments(
        {DOCUMENT_ID: {}, OTHER_DOCUMENT: live_document.DOCUMENT_GONE_REASON}
    )

    publish(fake, viewer_command(lon=2.35, lat=48.85), monkeypatch, token=caller)

    assert fake.joined == [DOCUMENT_ID]


def test_the_sweep_rejoins_no_more_documents_than_its_cap(
    caller, monkeypatch, live_data
):
    """What a tool call pays for housekeeping has to stay bounded."""
    documents = {DOCUMENT_ID: {}}
    for index in range(5):
        document_id = f"1111111{index}-2222-4333-8444-555555555555"
        documents[document_id] = live_document.DOCUMENT_GONE_REASON
        tagged_file(
            live_data,
            f"{index}Kq4mBc7XdWnRtYuIoPaSdFgHjKlZxCvBnMqWeRtYu",
            document_id,
            "agent:u1",
            age_seconds=OLD_ENOUGH + index,
        )
    fake = ManyDocuments(documents)

    publish(fake, viewer_command(lon=2.35, lat=48.85), monkeypatch, token=caller)

    assert len(fake.joined) == 1 + live_document.SWEEP_DOCUMENT_LIMIT


# ── expiry, for the files no document can answer for ─────────────────────


def test_a_file_nothing_has_drawn_for_long_enough_expires(
    caller, monkeypatch, live_data
):
    """No tag to trace, no fetch in the window: the last line reaches it."""
    live_data.mkdir(parents=True, exist_ok=True)
    stale = live_data / f"{OLD_TOKEN}.geojson"
    stale.write_text("{}")
    when = time.time() - UNUSED_TOO_LONG
    os.utime(stale, (when, when))
    tag = live_data / f"{OTHER_TOKEN}.json"
    tagged_file(
        live_data, OTHER_TOKEN, OTHER_DOCUMENT, age_seconds=UNUSED_TOO_LONG
    )
    fake = FakeAgora()

    publish(fake, viewer_command(lon=2.35, lat=48.85), monkeypatch, token=caller)

    assert not stale.exists()
    assert not (live_data / f"{OTHER_TOKEN}.geojson").exists()
    assert not tag.exists()


def test_a_young_file_is_never_expired(caller, monkeypatch, live_data):
    live_data.mkdir(parents=True, exist_ok=True)
    fresh = live_data / f"{OLD_TOKEN}.geojson"
    fresh.write_text("{}")
    fake = FakeAgora()

    publish(fake, viewer_command(lon=2.35, lat=48.85), monkeypatch, token=caller)

    assert fresh.exists()


def test_a_file_the_sweep_verified_is_kept_however_old_it_is(
    caller, monkeypatch, live_data
):
    """The document still draws it, so age is no evidence it is dead."""
    data, _ = tagged_file(
        live_data, OLD_TOKEN, OTHER_DOCUMENT, "agent:u1", age_seconds=UNUSED_TOO_LONG
    )
    fake = ManyDocuments(
        {DOCUMENT_ID: {}, OTHER_DOCUMENT: layer_holding(OLD_TOKEN)}
    )

    publish(fake, viewer_command(lon=2.35, lat=48.85), monkeypatch, token=caller)

    assert data.exists()
    # and it was dated as used, so the next publish need not rejoin to keep it
    assert time.time() - data.stat().st_mtime < 60


def test_a_file_the_bound_document_draws_is_kept_however_old_it_is(
    caller, monkeypatch, live_data
):
    live_data.mkdir(parents=True, exist_ok=True)
    grandfathered = live_data / f"{OLD_TOKEN}.geojson"
    grandfathered.write_text("{}")
    when = time.time() - UNUSED_TOO_LONG
    os.utime(grandfathered, (when, when))
    fake = FakeAgora(
        snapshot={**SNAPSHOT, "state": {"layers": layer_holding(OLD_TOKEN)}}
    )

    publish(fake, viewer_command(lon=2.35, lat=48.85), monkeypatch, token=caller)

    assert grandfathered.exists()


def test_expiry_never_leaves_the_published_directory(live_data, tmp_path):
    outside = tmp_path / "secret.geojson"
    outside.write_text("do not delete me")
    live_data.mkdir(parents=True, exist_ok=True)
    link = live_data / f"{OLD_TOKEN}.geojson"
    link.symlink_to(outside)
    when = time.time() - UNUSED_TOO_LONG
    os.utime(link, (when, when), follow_symlinks=False)

    live_document.expire_layer_data(set())

    # the link resolves out of the tree, so confinement drops it whatever its age
    assert outside.exists()
    assert link.exists()


def test_refreshing_only_dates_files_inside_the_directory(live_data, tmp_path):
    outside = tmp_path / "secret.geojson"
    outside.write_text("do not touch me")
    when = time.time() - UNUSED_TOO_LONG
    os.utime(outside, (when, when))
    live_data.mkdir(parents=True, exist_ok=True)
    (live_data / f"{OLD_TOKEN}.geojson").symlink_to(outside)

    live_document.refresh_layer_data([OLD_TOKEN, "../secret", "short"])

    assert time.time() - outside.stat().st_mtime > UNUSED_TOO_LONG - 60


def test_a_published_url_is_recognised_as_ours(live_data):
    assert live_document.live_data_token(f"/agent/live-data/{OLD_TOKEN}") == OLD_TOKEN
    assert live_document.live_data_token(f"/agent/live-data/{OLD_TOKEN}.geojson") is None
    assert live_document.live_data_token(f"/agent/live-data/{OLD_TOKEN}/more") is None
    assert live_document.live_data_token("/agent/live-data/short") is None
    assert live_document.live_data_token("/agent/live-data/") is None
    assert live_document.live_data_token("") is None


# ── the camera ───────────────────────────────────────────────────────────


def test_a_fly_to_moves_the_agents_presence(caller, monkeypatch):
    fake = FakeAgora()

    note = publish(
        fake, viewer_command(lon=2.35, lat=48.85), monkeypatch, token=caller
    )

    assert presence(fake) == [
        {
            "type": "presence",
            "cursor": None,
            "selection": [],
            # zoom 16 is what the viewer's own fly_to lands on at its default
            # camera height of 1000 metres
            "viewport": {"center": [2.35, 48.85], "zoom": 16},
        }
    ]
    assert note == "Live document: camera moved."


def test_the_last_camera_command_is_the_one_that_lands(caller, monkeypatch):
    fake = FakeAgora()
    result = "\n".join(
        [
            viewer_command(lon=1.0, lat=1.0),
            viewer_command(lon=2.35, lat=48.85, height=5000),
        ]
    )

    publish(fake, result, monkeypatch, token=caller)

    (frame,) = presence(fake)
    assert frame["viewport"] == {"center": [2.35, 48.85], "zoom": 14}


def test_a_command_that_does_not_move_the_camera_is_ignored(caller, monkeypatch):
    fake = FakeAgora()

    note = publish(
        fake, viewer_command("marker.add", lon=1.0, lat=1.0), monkeypatch, token=caller
    )

    assert note is None
    assert fake.received == []


def test_the_height_to_zoom_curve_is_the_viewers():
    assert live_document.height_to_zoom(1000) == 16
    assert live_document.height_to_zoom(5000) == 14
    # clamped at both ends, as the viewer clamps it
    assert live_document.height_to_zoom(1) == live_document.MAXIMUM_ZOOM
    assert live_document.height_to_zoom(10_000_000_000) == live_document.MINIMUM_ZOOM


# ── the fractional index ─────────────────────────────────────────────────


def test_the_first_index_is_the_one_the_viewer_generates():
    assert live_document.order_after(None) == "V"


def test_an_index_always_sorts_after_the_one_below_it():
    order = None
    for _ in range(200):
        following = live_document.order_after(order)
        assert order is None or following > order
        assert live_document.valid_order(following)
        order = following


def test_an_index_the_viewer_would_reject_is_not_built_on():
    entries = {"a": {"order": "V0"}, "b": {"order": ""}, "c": {"order": 7}}

    assert live_document.last_order(entries) is None
    assert live_document.last_order({"a": {"order": "W"}}) == "W"


# ── who the agent is ─────────────────────────────────────────────────────


def test_the_agent_is_its_own_identity_derived_from_the_caller(caller):
    subject, name = live_document.agent_identity(caller)

    assert subject == "agent:u1"
    assert name == "GeoLang agent (Ada)"


def test_a_forged_caller_token_is_nobody(monkeypatch):
    monkeypatch.setenv(SECRET_ENV, SECRET)

    assert live_document.agent_identity("not-a-jwt") is None
    assert live_document.agent_identity(mint(secret="another-platform-secret-0123456789")) is None
    assert live_document.agent_identity(None) is None


def test_the_agent_token_is_short_lived_and_scoped_to_agora(caller):
    subject, name = live_document.agent_identity(caller)
    token = live_document.sign_tool_token(
        subject,
        name,
        live_document.AGENT_TOKEN_LIFETIME_SECONDS,
        [AGORA_WRITE_SCOPE],
    )

    claims = jwt.decode(token, SECRET, algorithms=["HS256"])
    assert claims["sub"] == "agent:u1"
    assert claims["name"] == "GeoLang agent (Ada)"
    assert claims["exp"] - int(time.time()) <= live_document.AGENT_TOKEN_LIFETIME_SECONDS
    assert claims[TOOL_TOKEN_USE_CLAIM] == TOOL_TOKEN_USE
    assert claims[TOOL_SCOPE_CLAIM] == [AGORA_WRITE_SCOPE]
    assert "role" not in claims


def test_without_a_platform_secret_a_document_id_cannot_be_bound(monkeypatch):
    monkeypatch.delenv(SECRET_ENV, raising=False)
    fake = FakeAgora()

    note = publish(fake, ui_spec("depots.gpkg"), monkeypatch, token=None)

    assert fake.received == []
    assert "nothing was written" in note
    assert SECRET_ENV in note


# ── membership ───────────────────────────────────────────────────────────


def test_the_membership_grant_is_made_with_the_callers_own_token(caller, monkeypatch):
    monkeypatch.setenv(agora.AGORA_URL_ENV, "http://agora:3000")

    async def main():
        with respx.mock(base_url="http://agora:3000") as mock:
            route = mock.put(f"/documents/{DOCUMENT_ID}/members/agent:u1").respond(204)
            return route, await live_document.open_binding(DOCUMENT_ID, caller)

    route, bound = asyncio.run(main())

    assert bound.document_id == DOCUMENT_ID
    assert bound.subject == "agent:u1"
    # the agent writes as itself, never as the caller
    assert bound.token != caller
    assert jwt.decode(bound.token, SECRET, algorithms=["HS256"])["sub"] == "agent:u1"
    request = route.calls.last.request
    assert request.headers["authorization"] == f"Bearer {caller}"
    assert json.loads(request.content) == {"role": "edit"}


def test_a_caller_who_may_not_edit_writes_nothing(caller, monkeypatch):
    """agora refuses the grant, so the agent never reaches the document."""
    monkeypatch.setenv(agora.AGORA_URL_ENV, "http://agora:3000")

    with respx.mock(base_url="http://agora:3000") as mock:
        mock.put(url__startswith="http://").respond(
            403, json={"error": "edit role required"}
        )
        note = asyncio.run(
            live_document.publish(
                DOCUMENT_ID,
                caller,
                "emit_ui_spec",
                ui_spec("depots.gpkg"),
                reader(**{"depots.gpkg": POINT}),
            )
        )

    assert note == "Live document: nothing was written, agora refused the request: edit role required"


# ── share links ──────────────────────────────────────────────────────────


def test_a_share_link_writes_as_its_own_session(monkeypatch):
    """No platform identity and no grant: the link is the whole authority."""
    fake = FakeAgora()

    async def main():
        async with serve(fake.handle, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            base = f"http://127.0.0.1:{port}"
            monkeypatch.setenv(agora.AGORA_URL_ENV, base)
            with respx.mock(base_url=base, assert_all_called=False) as mock:
                mock.get(f"/links/{LINK_TOKEN}").respond(
                    200,
                    json={
                        "doc": DOCUMENT_ID,
                        "role": "edit",
                        "sessionToken": "session.jwt",
                    },
                )
                grant = mock.put(url__startswith="http://").respond(204)
                note = await live_document.publish(
                    LINK_TOKEN, None, "emit_ui_spec", ui_spec("depots.gpkg"), reader(**{"depots.gpkg": POINT})
                )
                return note, grant.called

    note, granted = asyncio.run(main())

    assert note == "Live document: 1 layer published."
    assert granted is False
    assert fake.authorization == "Bearer session.jwt"


def test_a_read_only_share_link_is_refused(monkeypatch):
    monkeypatch.setenv(agora.AGORA_URL_ENV, "http://agora:3000")

    with respx.mock(base_url="http://agora:3000") as mock:
        mock.get(f"/links/{LINK_TOKEN}").respond(
            200, json={"doc": DOCUMENT_ID, "role": "view", "sessionToken": "session.jwt"}
        )
        note = asyncio.run(
            live_document.publish(
                LINK_TOKEN, None, "emit_ui_spec", ui_spec("depots.gpkg"), reader(**{"depots.gpkg": POINT})
            )
        )

    assert note == "Live document: nothing was written, that share link is read only"


# ── failure never costs the tool result ──────────────────────────────────


def test_an_unreachable_agora_is_a_note_and_nothing_more(caller, monkeypatch):
    # nothing listening on this port, so the connection is refused outright
    monkeypatch.setenv(agora.AGORA_URL_ENV, "http://127.0.0.1:1")

    with respx.mock(base_url="http://127.0.0.1:1") as mock:
        mock.put(url__startswith="http://").respond(204)
        note = asyncio.run(
            live_document.publish(
                DOCUMENT_ID, caller, "emit_ui_spec", ui_spec("depots.gpkg"), reader(**{"depots.gpkg": POINT})
            )
        )

    assert note.startswith("Live document: nothing was written, agora is unreachable")


def test_a_refused_write_is_a_note_and_nothing_more(caller, monkeypatch):
    fake = FakeAgora(error="document state limit reached")

    note = publish(
        fake,
        ui_spec("depots.gpkg"),
        monkeypatch,
        read=reader(**{"depots.gpkg": POINT}),
        token=caller,
    )

    assert "document state limit reached" in note

import asyncio
import io
import json
import sys
import zipfile
from pathlib import Path

import geopandas as gpd
import httpx
import pytest
import respx
from fastapi.testclient import TestClient
from shapely.geometry import Point
from starlette.datastructures import UploadFile

from src.agents.tools.batch_geocode import batch_geocode
from src.api import server
from src.api.upload_limits import (
    BYTES_PER_MEGABYTE,
    CALLER_BYTES_SPENT_REPLY,
    CALLER_FILES_SPENT_REPLY,
    DEFAULT_MAX_UNZIPPED_MEGABYTES,
    DEFAULT_MAX_ZIP_ENTRIES,
    UPLOAD_FILES_PER_CALLER_PER_DAY_ENV,
    UPLOAD_FILES_PER_DAY_ENV,
    UPLOAD_MAX_FILE_MEGABYTES_ENV,
    UPLOAD_MAX_REQUEST_MEGABYTES_ENV,
    UPLOAD_MAX_UNZIPPED_MEGABYTES_ENV,
    UPLOAD_MAX_ZIP_ENTRIES_ENV,
    UPLOAD_MEGABYTES_PER_CALLER_PER_DAY_ENV,
    UPLOAD_MEGABYTES_PER_DAY_ENV,
    UploadBudget,
    UploadLimits,
    checked_unzipped_bytes,
)
from src.core import utils
from src.core.auth import SECRET_ENV
from src.core.user_token import user_token_scope
from tests.geokode_fakes import fake_platform, geokode_hit
from tests.test_route_auth import SECRET, mint

client = TestClient(server.app)
notify_agent = server.notify_agent

LIMIT_ENVIRONMENT_NAMES = [
    UPLOAD_MAX_REQUEST_MEGABYTES_ENV,
    UPLOAD_MAX_FILE_MEGABYTES_ENV,
    UPLOAD_MAX_ZIP_ENTRIES_ENV,
    UPLOAD_MAX_UNZIPPED_MEGABYTES_ENV,
]
BUDGET_ENVIRONMENT_NAMES = [
    UPLOAD_FILES_PER_DAY_ENV,
    UPLOAD_FILES_PER_CALLER_PER_DAY_ENV,
    UPLOAD_MEGABYTES_PER_DAY_ENV,
    UPLOAD_MEGABYTES_PER_CALLER_PER_DAY_ENV,
]

SMALL_LIMIT_BYTES = 4096
BOUNDARY = "upload-limits-boundary"
STREAMED_CHUNK_BYTES = 1024
STREAMED_CHUNKS_OFFERED = 1000
MANY_ZIP_ENTRIES = 50
ZIP_ENTRY_LIMIT = 10
UNZIPPED_LIMIT_BYTES = BYTES_PER_MEGABYTE
BOMB_ENTRY_BYTES = 8 * BYTES_PER_MEGABYTE
DEFAULT_UPLOAD_LIMITS = UploadLimits(
    None, None, DEFAULT_MAX_ZIP_ENTRIES, DEFAULT_MAX_UNZIPPED_MEGABYTES * BYTES_PER_MEGABYTE
)
NO_UPLOAD_LIMITS = UploadLimits(None, None, None, None)
VRT_MARKER = "vrt-marker-7f3a"


def geojson(name="parcel", padding=0):
    return (
        '{"type":"FeatureCollection","features":[{"type":"Feature",'
        '"properties":{"name":"%s"},'
        '"geometry":{"type":"Point","coordinates":[1.0,2.0]}}]}' % (name + "x" * padding)
    ).encode()


def zipped(entries):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, content in entries:
            archive.writestr(name, content)
    return buffer.getvalue()


def zipped_zero_megabytes(megabytes):
    zero_megabyte = bytes(BYTES_PER_MEGABYTE)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        with archive.open("zeros.shp", "w") as entry:
            for _ in range(megabytes):
                entry.write(zero_megabyte)
    return buffer.getvalue()


def archive_with_too_many_entries():
    entry_count = DEFAULT_MAX_ZIP_ENTRIES + 1
    archive = zipped([(f"part_{index}.txt", b"x") for index in range(entry_count)])
    return archive, entry_count


def archive_too_large_unzipped():
    megabytes = DEFAULT_MAX_UNZIPPED_MEGABYTES + 1
    return zipped_zero_megabytes(megabytes), megabytes * BYTES_PER_MEGABYTE


ARCHIVES_OVER_THE_DEFAULT_ZIP_CAPS = [archive_with_too_many_entries, archive_too_large_unzipped]


@pytest.fixture(autouse=True)
def caller_directories(monkeypatch, tmp_path):
    monkeypatch.setenv(SECRET_ENV, SECRET)
    monkeypatch.setattr(utils, "EXEC_DIR", str(tmp_path))
    monkeypatch.setattr(utils, "OUTPUTS_ROOT", str(tmp_path / "outputs"))
    monkeypatch.setattr(utils, "USER_DATA_ROOT", tmp_path / "user_data")
    monkeypatch.setattr(server, "EXEC_DIR", str(tmp_path))

    async def no_notify(text, thread_id, authorization):
        return None

    monkeypatch.setattr(server, "notify_agent", no_notify)
    return tmp_path


@pytest.fixture
def limits(monkeypatch):
    def install(**limit_bytes):
        values = dict.fromkeys(
            ("max_request_bytes", "max_file_bytes", "max_zip_entries", "max_unzipped_bytes")
        )
        monkeypatch.setattr(server, "upload_limits", UploadLimits(**(values | limit_bytes)))

    return install


@pytest.fixture
def budget(monkeypatch):
    def install(**caps):
        values = dict.fromkeys(
            (
                "files_per_day",
                "files_per_caller_per_day",
                "bytes_per_day",
                "bytes_per_caller_per_day",
            )
        )
        monkeypatch.setattr(server, "upload_budget", UploadBudget(**(values | caps)))

    return install


def upload(subject, filename, content):
    return client.post(
        "/upload",
        files={"file": (filename, content)},
        headers={"Authorization": f"Bearer {mint(sub=subject)}"},
    )


def written_files(root):
    return sorted(
        path.relative_to(root).as_posix()
        for path in root.rglob("*")
        if path.is_file() and path.name != utils.CATALOGUE_NAME
    )


def test_a_normal_upload_still_works(caller_directories, limits, budget):
    limits(
        max_request_bytes=SMALL_LIMIT_BYTES,
        max_file_bytes=SMALL_LIMIT_BYTES,
        max_zip_entries=ZIP_ENTRY_LIMIT,
        max_unzipped_bytes=UNZIPPED_LIMIT_BYTES,
    )
    budget(files_per_caller_per_day=1, bytes_per_caller_per_day=SMALL_LIMIT_BYTES)

    response = upload("alice", "parcels.geojson", geojson())

    assert response.status_code == 200
    assert response.json()["row_count"] == 1
    assert [path.split("/")[-1] for path in written_files(caller_directories)] == [
        "parcels.geojson"
    ]


def test_a_zipped_upload_within_the_limits_still_unzips(caller_directories, limits):
    limits(max_zip_entries=ZIP_ENTRY_LIMIT, max_unzipped_bytes=UNZIPPED_LIMIT_BYTES)
    package = caller_directories / "parcels.gpkg"
    gpd.read_file(io.BytesIO(geojson())).to_file(package, driver="GPKG")
    archive = zipped([("layer/parcels.gpkg", package.read_bytes())])
    package.unlink()

    response = upload("alice", "bundle.zip", archive)

    assert response.status_code == 200
    assert response.json()["name"] == "parcels"
    assert [path.split("/", 2)[-1] for path in written_files(caller_directories)] == [
        "bundle.gpkg"
    ]


def test_a_body_over_the_request_limit_gets_413(caller_directories, limits):
    limits(max_request_bytes=SMALL_LIMIT_BYTES)

    response = upload("alice", "parcels.geojson", geojson(padding=SMALL_LIMIT_BYTES))

    assert response.status_code == 413
    assert written_files(caller_directories) == []


def test_a_body_with_no_length_stops_being_read_at_the_limit(caller_directories, limits):
    limits(max_request_bytes=SMALL_LIMIT_BYTES)
    preamble = (
        f"--{BOUNDARY}\r\n"
        'Content-Disposition: form-data; name="file"; filename="parcels.geojson"\r\n'
        "Content-Type: application/geo+json\r\n\r\n"
    ).encode()
    chunks_pulled = 0
    statuses = []

    async def receive():
        nonlocal chunks_pulled
        chunks_pulled += 1
        body = preamble if chunks_pulled == 1 else b"x" * STREAMED_CHUNK_BYTES
        more_body = chunks_pulled < STREAMED_CHUNKS_OFFERED
        return {"type": "http.request", "body": body, "more_body": more_body}

    async def send(message):
        if message["type"] == "http.response.start":
            statuses.append(message["status"])

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/upload",
        "raw_path": b"/upload",
        "root_path": "",
        "query_string": b"",
        "server": ("testserver", 80),
        "client": ("testclient", 50000),
        "headers": [
            (b"content-type", f"multipart/form-data; boundary={BOUNDARY}".encode()),
            (b"authorization", f"Bearer {mint(sub='alice')}".encode()),
        ],
    }

    asyncio.run(server.app(scope, receive, send))

    assert statuses == [413]
    assert chunks_pulled * STREAMED_CHUNK_BYTES < 2 * SMALL_LIMIT_BYTES
    assert chunks_pulled < STREAMED_CHUNKS_OFFERED
    assert written_files(caller_directories) == []


def test_a_file_over_the_file_limit_gets_413(caller_directories, limits):
    limits(max_file_bytes=SMALL_LIMIT_BYTES)

    response = upload("alice", "parcels.geojson", geojson(padding=SMALL_LIMIT_BYTES))

    assert response.status_code == 413
    assert written_files(caller_directories) == []


def test_a_zip_with_too_many_entries_is_refused_before_unzipping(caller_directories, limits):
    limits(max_zip_entries=ZIP_ENTRY_LIMIT)
    archive = zipped([(f"part_{index}.txt", b"x") for index in range(MANY_ZIP_ENTRIES)])

    response = upload("alice", "bomb.zip", archive)

    assert response.status_code == 413
    assert written_files(caller_directories) == []
    assert not any(path.name == "bomb" for path in caller_directories.rglob("*"))


def test_a_zip_declaring_a_huge_size_is_refused_before_unzipping(caller_directories, limits):
    limits(max_unzipped_bytes=UNZIPPED_LIMIT_BYTES)
    archive = zipped([("zeros.shp", bytes(BOMB_ENTRY_BYTES))])
    assert len(archive) < SMALL_LIMIT_BYTES * 4

    response = upload("alice", "bomb.zip", archive)

    assert response.status_code == 413
    assert written_files(caller_directories) == []
    assert not any(path.name == "bomb" for path in caller_directories.rglob("*"))


@pytest.mark.parametrize("entry", ["../escaped.shp", "/tmp/escaped.shp", "a/../../escaped.shp"])
def test_a_zip_entry_that_climbs_out_is_refused(caller_directories, limits, entry):
    limits()

    response = upload("alice", "climb.zip", zipped([(entry, b"x"), ("ok.shp", b"x")]))

    assert response.status_code == 400
    assert written_files(caller_directories) == []


@pytest.mark.parametrize("filename", ["..zip", "...zip", "...geojson"])
def test_a_filename_with_no_name_before_its_extension_is_refused(
    caller_directories, limits, filename
):
    limits()

    response = upload("alice", filename, zipped([("parcels.shp", b"x")]))

    assert response.status_code == 400
    assert "needs a name before its extension" in response.json()["detail"]
    assert written_files(caller_directories) == []


def geopackage(directory):
    package = directory / "parcels.gpkg"
    gpd.read_file(io.BytesIO(geojson())).to_file(package, driver="GPKG")
    content = package.read_bytes()
    package.unlink()
    return content


UPLOAD_CONTENT_BY_SUFFIX = {
    ".geojson": lambda directory: geojson(),
    ".json": lambda directory: geojson(),
    ".gpkg": geopackage,
    ".zip": lambda directory: zipped([("parcels.gpkg", geopackage(directory))]),
    ".csv": lambda directory: b"name,lat,lon\nparcel,2.0,1.0\n",
}


@pytest.mark.parametrize("suffix", [*server.UPLOAD_SUFFIXES, ".GeoJSON", ".ZIP"])
def test_every_accepted_suffix_is_read(caller_directories, limits, suffix):
    limits()
    content = UPLOAD_CONTENT_BY_SUFFIX[suffix.lower()](caller_directories)

    response = upload("alice", f"parcels{suffix}", content)

    assert response.status_code == 200
    assert response.json()["row_count"] == 1


@pytest.mark.parametrize(
    ("filename", "content"),
    [
        ("parcels.txt", geojson()),
        ("parcels.vrt", geojson()),
        ("parcels.kml", geojson()),
        ("parcels.shz", zipped([("parcels.shp", b"x")])),
        ("PARCELS.SHZ", zipped([("parcels.shp", b"x")])),
        ("parcels", geojson()),
    ],
)
def test_an_unlisted_suffix_gets_415_before_anything_is_written_or_charged(
    caller_directories, limits, budget, filename, content
):
    limits()
    budget(files_per_caller_per_day=1, bytes_per_caller_per_day=SMALL_LIMIT_BYTES)

    response = upload("alice", filename, content)

    assert response.status_code == 415
    assert written_files(caller_directories) == []
    assert server.upload_budget.file_budget.spent_today == 0
    assert server.upload_budget.byte_budget.spent_today == 0


def test_a_vrt_document_named_geojson_does_not_read_the_file_it_names(
    caller_directories, limits, tmp_path_factory
):
    limits()
    outside = tmp_path_factory.mktemp("outside")
    named_file = outside / "named.csv"
    named_file.write_text(f"name,lon,lat\n{VRT_MARKER},1.0,2.0\n")
    document = (
        "<OGRVRTDataSource><OGRVRTLayer name=\"named\">"
        f"<SrcDataSource>{named_file}</SrcDataSource>"
        "<GeometryType>wkbPoint</GeometryType>"
        '<GeometryField encoding="PointFromColumns" x="lon" y="lat"/>'
        "</OGRVRTLayer></OGRVRTDataSource>"
    )

    response = upload("alice", "parcels.geojson", document.encode())

    assert response.status_code != 200
    assert VRT_MARKER not in response.text
    assert written_files(caller_directories) == []


@pytest.mark.parametrize("filename", ["parcels.geojson", "parcels.json", "parcels.gpkg"])
def test_a_gdalg_document_does_not_read_the_file_it_names(
    caller_directories, limits, tmp_path_factory, filename
):
    limits()
    outside = tmp_path_factory.mktemp("outside")
    named_file = outside / "named.csv"
    named_file.write_text(f"name,lon,lat\n{VRT_MARKER},1.0,2.0\n")
    document = json.dumps(
        {
            "type": "gdal_streamed_alg",
            "command_line": f"gdal vector pipeline ! read {named_file}",
        }
    )

    response = upload("alice", filename, document.encode())

    assert response.status_code != 200
    assert VRT_MARKER not in response.text
    assert written_files(caller_directories) == []


def test_the_callers_upload_count_refuses_the_next_upload_with_429(
    caller_directories, budget
):
    budget(files_per_caller_per_day=2)

    assert upload("alice", "first.geojson", geojson()).status_code == 200
    assert upload("alice", "second.geojson", geojson()).status_code == 200
    refused = upload("alice", "third.geojson", geojson())

    assert refused.status_code == 429
    assert refused.json()["detail"] == CALLER_FILES_SPENT_REPLY
    assert not any(path.name == "third.geojson" for path in caller_directories.rglob("*"))
    assert upload("bob", "first.geojson", geojson()).status_code == 200


def test_a_zip_is_charged_its_unzipped_size_against_the_daily_bytes(
    caller_directories, limits, budget
):
    limits()
    budget(bytes_per_caller_per_day=UNZIPPED_LIMIT_BYTES)
    archive = zipped([("zeros.shp", bytes(2 * UNZIPPED_LIMIT_BYTES))])
    assert len(archive) < UNZIPPED_LIMIT_BYTES

    refused = upload("alice", "bundle.zip", archive)

    assert refused.status_code == 429
    assert refused.json()["detail"] == CALLER_BYTES_SPENT_REPLY
    assert written_files(caller_directories) == []



def draw(subject, name, padding=0):
    return client.post(
        "/draw",
        json={"geojson": json.loads(geojson(padding=padding)), "name": name},
        headers={"Authorization": f"Bearer {mint(sub=subject)}"},
    )


def test_a_drawing_over_the_body_limit_gets_413(caller_directories):
    response = draw("alice", "plot", padding=server.DRAW_MAX_BODY_BYTES)

    assert response.status_code == 413
    assert written_files(caller_directories) == []


def test_a_drawing_is_charged_its_written_size_against_the_callers_budget(
    caller_directories, budget
):
    budget(files_per_caller_per_day=1, bytes_per_caller_per_day=UNZIPPED_LIMIT_BYTES)

    assert draw("alice", "plot").status_code == 200
    [written] = caller_directories.rglob("plot.gpkg")
    assert server.upload_budget.byte_budget.spent_today_by_caller == {
        "alice": written.stat().st_size
    }
    refused = draw("alice", "second")

    assert refused.status_code == 429
    assert refused.json()["detail"] == CALLER_FILES_SPENT_REPLY
    assert not any(caller_directories.rglob("second.gpkg"))


def test_a_drawing_over_the_callers_daily_bytes_is_not_written(caller_directories, budget):
    budget(bytes_per_caller_per_day=SMALL_LIMIT_BYTES)

    refused = draw("alice", "plot")

    assert refused.status_code == 429
    assert refused.json()["detail"] == CALLER_BYTES_SPENT_REPLY
    assert written_files(caller_directories) == []


UTM_ZONE_17_NORTH = "EPSG:32617"
# 500 km east is the zone's central meridian, 81 degrees west, and 0 north is the equator
UTM_POINT = Point(500_000, 0)


def points(point=Point(1.0, 2.0), crs="EPSG:4326", **columns):
    count = len(next(iter(columns.values()), [None]))
    return gpd.GeoDataFrame(columns, geometry=[point] * count, crs=crs)


def zipped_shapefile(layer, name, directory):
    directory.mkdir()
    layer.to_file(directory / f"{name}.shp")
    return zipped([(part.name, part.read_bytes()) for part in directory.iterdir()])


def get(subject, path):
    return client.get(path, headers={"Authorization": f"Bearer {mint(sub=subject)}"})


def test_a_projected_geojson_is_stored_in_longitude_and_latitude(tmp_path_factory):
    source = tmp_path_factory.mktemp("source") / "sites.geojson"
    points(UTM_POINT, UTM_ZONE_17_NORTH, name=["depot"]).to_file(source, driver="GeoJSON")

    response = upload("alice", "sites.geojson", source.read_bytes())

    assert response.status_code == 200, response.text
    assert response.json()["bbox"] == pytest.approx([-81, 0, -81, 0], abs=1e-6)
    [served] = get("alice", f"/geojson/{response.json()['filename']}").json()["features"]
    assert served["geometry"]["coordinates"] == pytest.approx([-81, 0], abs=1e-6)


def test_a_projected_geopackage_is_read_back_in_longitude_and_latitude(tmp_path_factory):
    source = tmp_path_factory.mktemp("source") / "sites.gpkg"
    points(UTM_POINT, UTM_ZONE_17_NORTH, name=["depot"]).to_file(source, driver="GPKG")

    assert upload("alice", "sites.gpkg", source.read_bytes()).status_code == 200

    [served] = get("alice", "/geojson/sites.gpkg").json()["features"]
    assert served["geometry"]["coordinates"] == pytest.approx([-81, 0], abs=1e-6)


def test_metres_with_no_crs_are_refused(caller_directories, tmp_path_factory):
    shapefile = zipped_shapefile(
        points(UTM_POINT, crs=None, name=["depot"]),
        "sites",
        tmp_path_factory.mktemp("source") / "sites",
    )
    for filename, content in [
        ("sites.zip", shapefile),
        ("sites.csv", b"name,x,y\ndepot,500000,0\n"),
        ("sites.geojson", geojson().replace(b"[1.0,2.0]", b"[500000,0]")),
    ]:
        response = upload("alice", filename, content)

        assert response.status_code == 400, filename
        assert "not longitude and latitude" in response.json()["detail"]
    assert written_files(caller_directories) == []
    assert get("alice", "/datasets").json() == []


def test_degrees_with_no_crs_are_stored_with_one(caller_directories, tmp_path_factory):
    layer = points(crs=None, fid=[7, 7])
    content = zipped_shapefile(layer, "sites", tmp_path_factory.mktemp("source") / "sites")

    assert upload("alice", "sites.zip", content).status_code == 200

    [stored] = caller_directories.rglob("sites.gpkg")
    read_back = gpd.read_file(stored)
    assert read_back.crs.to_epsg() == 4326
    assert read_back["fid"].tolist() == [7, 7]


def test_two_zips_holding_the_same_filename_are_two_datasets(tmp_path_factory):
    source = tmp_path_factory.mktemp("source")
    for year in (2023, 2024):
        content = zipped_shapefile(points(year=[year]), "parcels", source / str(year))
        assert upload("alice", f"{year}.zip", content).status_code == 200

    datasets = get("alice", "/datasets").json()

    years_read = [
        get("alice", f"/geojson/{dataset['filename']}").json()["features"][0]["properties"]["year"]
        for dataset in datasets
    ]
    assert years_read == [2023, 2024]


def test_a_zip_of_several_layers_is_refused_by_name(caller_directories):
    response = upload(
        "alice", "bundle.zip", zipped([("roads.shp", b"x"), ("rail/stations.shp", b"x")])
    )

    assert response.status_code == 400
    assert "roads.shp, rail/stations.shp" in response.json()["detail"]
    assert written_files(caller_directories) == []


def test_the_macos_copy_of_a_layer_is_not_a_second_layer(caller_directories):
    archive = zipped(
        [
            ("__MACOSX/._parcels.gpkg", b"x"),
            ("parcels.gpkg", geopackage(caller_directories)),
        ]
    )

    response = upload("alice", "bundle.zip", archive)

    assert response.status_code == 200, response.text
    assert response.json()["row_count"] == 1


def test_an_address_csv_is_kept_for_batch_geocode(monkeypatch, geokode_env):
    monkeypatch.setitem(
        sys.modules, "requests", fake_platform(lambda query: [geokode_hit(52.6, -1.1)])
    )

    response = upload("alice", "stores.csv", b"store,address\nA,1 High Street\nB,2 Low Road\n")

    assert response.status_code == 200, response.text
    dataset = response.json()
    assert dataset["geometry_type"] == "Table without coordinates"
    assert dataset["crs"] is None
    assert dataset["row_count"] == 2
    assert get("alice", "/datasets").json() == [dataset]
    with user_token_scope(mint(sub="alice")):
        result = batch_geocode(input_csv_path=dataset["filename"])
    assert "Geocoded 2 of 2 addresses" in result


def on_the_event_loop():
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


def test_layers_are_read_and_written_off_the_event_loop(monkeypatch):
    read_layer_file = server.read_layer_file
    to_file = gpd.GeoDataFrame.to_file
    calls = []

    def watched_read(path):
        calls.append(("read", on_the_event_loop()))
        return read_layer_file(path)

    def watched_write(layer, *arguments, **options):
        calls.append(("write", on_the_event_loop()))
        return to_file(layer, *arguments, **options)

    monkeypatch.setattr(server, "read_layer_file", watched_read)
    monkeypatch.setattr(gpd.GeoDataFrame, "to_file", watched_write)

    assert upload("alice", "parcels.geojson", geojson()).status_code == 200
    assert get("alice", "/geojson/parcels.geojson").status_code == 200
    assert get("alice", "/stats/parcels.geojson").status_code == 200
    assert draw("alice", "plot").status_code == 200

    assert calls == [("read", False)] * 3 + [("write", False)]


def test_a_layer_too_large_to_convert_gets_413(monkeypatch):
    content = geojson()
    assert upload("alice", "parcels.geojson", content).status_code == 200
    monkeypatch.setattr(server, "MAXIMUM_GEOJSON_SOURCE_BYTES", len(content) - 1)

    response = get("alice", "/geojson/parcels.geojson")

    assert response.status_code == 413
    assert "parcels.geojson is too large" in response.json()["detail"]


def set_limit_environment(monkeypatch, value):
    for name in LIMIT_ENVIRONMENT_NAMES + BUDGET_ENVIRONMENT_NAMES:
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)


@pytest.mark.parametrize(
    ("value", "expected_limits"),
    [(None, DEFAULT_UPLOAD_LIMITS), ("", DEFAULT_UPLOAD_LIMITS), ("0", NO_UPLOAD_LIMITS)],
)
def test_unset_means_the_default_and_zero_means_no_limit(
    monkeypatch, value, expected_limits
):
    set_limit_environment(monkeypatch, value)

    assert UploadLimits.from_environment() == expected_limits
    upload_budget = UploadBudget.from_environment()
    for daily_budget in (upload_budget.file_budget, upload_budget.byte_budget):
        assert daily_budget.limit_per_day is None
        assert daily_budget.limit_per_caller_per_day is None


def test_megabyte_variables_are_read_as_megabytes(monkeypatch):
    monkeypatch.setenv(UPLOAD_MAX_FILE_MEGABYTES_ENV, "3")

    assert UploadLimits.from_environment().max_file_bytes == 3 * BYTES_PER_MEGABYTE


@pytest.mark.parametrize("name", LIMIT_ENVIRONMENT_NAMES + BUDGET_ENVIRONMENT_NAMES)
@pytest.mark.parametrize("value", ["-1", "ten", "2.5"])
def test_an_invalid_limit_fails_startup(monkeypatch, name, value):
    monkeypatch.setenv(name, value)

    with pytest.raises(RuntimeError) as raised:
        UploadLimits.from_environment()
        UploadBudget.from_environment()

    assert name in str(raised.value)


@pytest.mark.parametrize("build_archive", ARCHIVES_OVER_THE_DEFAULT_ZIP_CAPS)
@pytest.mark.parametrize("value", [None, ""])
def test_unset_zip_caps_refuse_archives_over_the_defaults(
    caller_directories, monkeypatch, value, build_archive
):
    set_limit_environment(monkeypatch, value)
    monkeypatch.setattr(server, "upload_limits", UploadLimits.from_environment())
    archive, _ = build_archive()

    response = upload("alice", "bomb.zip", archive)

    assert response.status_code == 413
    assert written_files(caller_directories) == []


@pytest.mark.parametrize("build_archive", ARCHIVES_OVER_THE_DEFAULT_ZIP_CAPS)
def test_zero_zip_caps_accept_archives_over_the_defaults(
    monkeypatch, tmp_path, build_archive
):
    set_limit_environment(monkeypatch, "0")
    archive, unzipped_bytes = build_archive()
    upload_file = UploadFile(io.BytesIO(archive), filename="bomb.zip")
    limits = UploadLimits.from_environment()

    total = checked_unzipped_bytes(upload_file, tmp_path / "bomb", limits)

    assert total == unzipped_bytes


def test_an_invalid_zip_cap_names_its_default(monkeypatch):
    monkeypatch.setenv(UPLOAD_MAX_ZIP_ENTRIES_ENV, "ten")

    with pytest.raises(RuntimeError) as raised:
        UploadLimits.from_environment()

    assert f"Unset means {DEFAULT_MAX_ZIP_ENTRIES} zip entries, 0 means no limit." in str(
        raised.value
    )


def damaged_zip(compression, directory):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=compression) as archive:
        archive.writestr("parcels.gpkg", geopackage(directory))
    content = bytearray(buffer.getvalue())
    content[len(content) // 2] ^= 0xFF
    return bytes(content)


@pytest.mark.parametrize("compression", [zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED])
def test_a_damaged_zip_gets_400_before_anything_is_written_or_charged(
    caller_directories, budget, compression
):
    budget(files_per_caller_per_day=1, bytes_per_caller_per_day=BYTES_PER_MEGABYTE)

    response = upload("alice", "parcels.zip", damaged_zip(compression, caller_directories))

    assert response.status_code == 400, response.text
    assert written_files(caller_directories) == []
    assert server.upload_budget.file_budget.spent_today == 0
    assert server.upload_budget.byte_budget.spent_today == 0


@pytest.mark.parametrize("build_archive", ARCHIVES_OVER_THE_DEFAULT_ZIP_CAPS)
def test_a_zip_over_a_cap_is_refused_without_reading_its_entries(
    monkeypatch, limits, build_archive
):
    limits(
        max_zip_entries=DEFAULT_MAX_ZIP_ENTRIES,
        max_unzipped_bytes=DEFAULT_MAX_UNZIPPED_MEGABYTES * BYTES_PER_MEGABYTE,
    )
    archive, _ = build_archive()
    entries_read = []
    monkeypatch.setattr(
        zipfile.ZipFile, "open", lambda self, entry, *_, **__: entries_read.append(entry)
    )

    assert upload("alice", "bomb.zip", archive).status_code == 413
    assert entries_read == []


def upload_to_expired_session(headers):
    return client.post(
        "/upload",
        files={"file": ("parcels.geojson", geojson())},
        data={"thread_id": "expired"},
        headers=headers,
    )


def draw_in_expired_session(headers):
    drawing = {"name": "plot", "geojson": json.loads(geojson()), "thread_id": "expired"}
    return client.post("/draw", json=drawing, headers=headers)


@pytest.mark.parametrize("send", [upload_to_expired_session, draw_in_expired_session])
def test_a_stored_layer_reports_that_the_expired_session_got_no_note(monkeypatch, send):
    monkeypatch.setattr(server, "notify_agent", notify_agent)
    with respx.mock(base_url=server.SIBYL_URL) as sibyl:
        sibyl.post("/sessions/expired/messages").mock(return_value=httpx.Response(404))

        response = send({"Authorization": f"Bearer {mint(sub='alice')}"})

    assert response.status_code == 200, response.text
    assert "expired" in response.json()["notify_error"]
    [stored] = get("alice", "/datasets").json()
    assert "notify_error" not in stored


STORES_CSV = b"name,lat,lon\ndepot,2.0,1.0\n"


def names_served(filename):
    features = get("alice", f"/geojson/{filename}").json()["features"]
    return [feature["properties"]["name"] for feature in features]


def datasets_stored():
    return [dataset["filename"] for dataset in get("alice", "/datasets").json()]


@pytest.mark.parametrize(
    ("filename", "good", "damaged"),
    [
        ("stores.geojson", geojson("kept"), b"not geodata"),
        ("stores.csv", STORES_CSV.replace(b"depot", b"kept"), b"name,x,y\ndepot,500000,0\n"),
    ],
)
def test_a_failed_upload_keeps_the_dataset_it_was_to_replace(
    caller_directories, filename, good, damaged
):
    stored = upload("alice", filename, good).json()["filename"]

    assert upload("alice", filename, damaged).status_code != 200

    assert names_served(stored) == ["kept"]
    assert datasets_stored() == [stored]
    assert len(written_files(caller_directories)) == 1


def test_an_upload_does_not_replace_a_dataset_of_another_filename(caller_directories):
    package = geopackage(caller_directories)
    assert upload("alice", "stores.gpkg", package).json()["filename"] == "stores.gpkg"

    converted = upload("alice", "stores.csv", STORES_CSV).json()["filename"]

    assert converted == "stores_2.gpkg"
    assert names_served("stores.gpkg") == ["parcel"]
    assert names_served(converted) == ["depot"]
    assert datasets_stored() == ["stores.gpkg", "stores_2.gpkg"]

    again = upload("alice", "stores.csv", STORES_CSV.replace(b"depot", b"moved")).json()
    assert again["filename"] == converted
    assert names_served(converted) == ["moved"]
    assert len(written_files(caller_directories)) == 2


def test_an_upload_stored_with_another_suffix_replaces_the_first(
    caller_directories, tmp_path_factory
):
    projected = tmp_path_factory.mktemp("source") / "stores.geojson"
    points(UTM_POINT, UTM_ZONE_17_NORTH, name=["depot"]).to_file(projected, driver="GeoJSON")
    assert upload("alice", "stores.geojson", geojson()).json()["filename"] == "stores.geojson"

    response = upload("alice", "stores.geojson", projected.read_bytes())

    assert response.json()["filename"] == "stores.gpkg"
    assert datasets_stored() == ["stores.gpkg"]
    assert len(written_files(caller_directories)) == 1


def test_an_upload_named_like_the_catalogue_is_stored_beside_it():
    assert upload("alice", "catalogue.json", geojson()).json()["filename"] == "catalogue_2.json"

    assert datasets_stored() == ["catalogue_2.json"]
    assert names_served("catalogue_2.json") == ["parcel"]


def test_a_drawing_replaces_only_the_drawing_of_its_name(caller_directories):
    package = geopackage(caller_directories)
    assert upload("alice", "stores.gpkg", package).json()["filename"] == "stores.gpkg"

    first = draw("alice", "stores").json()["filename"]
    again = draw("alice", "stores", padding=2).json()["filename"]
    other = draw("alice", "stores?").json()["filename"]

    assert [first, again, other] == ["stores_2.gpkg", "stores_2.gpkg", "stores_.gpkg"]
    assert names_served("stores.gpkg") == ["parcel"]
    assert names_served(first) == ["parcelxx"]
    assert datasets_stored() == ["stores.gpkg", "stores_2.gpkg", "stores_.gpkg"]
    assert draw("alice", "stores!").json()["filename"] == "stores__2.gpkg"
    assert upload("alice", "stores.gpkg", package).json()["filename"] == "stores.gpkg"


@pytest.mark.parametrize(
    "save", [lambda: draw("alice", "zones"), lambda: upload("alice", "zones.csv", STORES_CSV)]
)
def test_a_dataset_does_not_take_the_name_of_a_tool_output(save):
    with user_token_scope(mint(sub="alice")):
        output = Path(utils.caller_outputs_dir()) / "zones.gpkg"
    points(name=["tool result"]).to_file(output, driver="GPKG")

    stored = save().json()["filename"]

    assert stored == "zones_2.gpkg"
    assert names_served("zones.gpkg") == ["tool result"]
    assert names_served(stored) != ["tool result"]


def test_a_failed_save_keeps_the_drawing_that_was_there(monkeypatch, caller_directories):
    stored = draw("alice", "plot").json()["filename"]
    write_bytes = Path.write_bytes

    def half_written(path, content):
        write_bytes(path, content[: len(content) // 2])
        raise OSError("disk full")

    monkeypatch.setattr(Path, "write_bytes", half_written)
    with pytest.raises(OSError, match="disk full"):
        draw("alice", "plot", padding=2)

    assert names_served(stored) == ["parcel"]
    assert len(written_files(caller_directories)) == 1

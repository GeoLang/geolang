import sys
from types import SimpleNamespace

import geopandas as gpd
import osmium
import pytest
from shapely.geometry import LineString, Point, box

from src.agents.tools._osm_features import (
    osm_date_around,
    osm_features_around,
    osm_features_inside,
)
from src.agents.tools.score_sites import score_sites
from src.agents.tools.trade_area import trade_area
from src.core import utils
from src.core.osm_extract import (
    COVERAGE_LAYER,
    TAG_KEYS,
    build_osm_extract,
    require_every_way,
    write_coverage,
)

COVERAGE = box(7.40, 43.70, 7.46, 43.76)
SEARCHED = box(7.41, 43.72, 7.43, 43.74)


@pytest.fixture
def extract(tmp_path, monkeypatch):
    monkeypatch.setattr(utils, "EXEC_DIR", str(tmp_path))
    monkeypatch.setattr(utils, "OUTPUTS_ROOT", str(tmp_path / "outputs"))
    path = tmp_path / "osm" / "region.gpkg"
    path.parent.mkdir()
    return path


@pytest.fixture
def overpass(monkeypatch):
    asked = []

    def features_from_polygon(polygon, tags):
        asked.append(tags)
        return gpd.GeoDataFrame({"shop": ["bakery"]}, geometry=[Point(7.42, 43.73)], crs=4326)

    monkeypatch.setitem(
        sys.modules, "osmnx", SimpleNamespace(features_from_polygon=features_from_polygon)
    )
    return asked


def write_extract(path, osm_date=None):
    def write(layer, rows, geometries):
        columns = {key: [row.get(key) for row in rows] for key in TAG_KEYS}
        gpd.GeoDataFrame(columns, geometry=geometries, crs="EPSG:4326").astype(
            {key: "object" for key in TAG_KEYS}
        ).to_file(path, layer=layer, driver="GPKG")

    write(
        "points",
        [{"amenity": "cafe"}, {"amenity": "bar"}, {"amenity": "cafe"}],
        [Point(7.42, 43.73), Point(7.42, 43.73), Point(7.45, 43.75)],
    )
    write("lines", [{"highway": "primary"}], [LineString([(7.41, 43.73), (7.43, 43.73)])])
    write("multipolygons", [{"shop": "mall"}], [box(7.42, 43.73, 7.421, 43.731)])
    gpd.GeoDataFrame({"osm_date": [osm_date]}, geometry=[COVERAGE], crs="EPSG:4326").to_file(
        path, layer=COVERAGE_LAYER, driver="GPKG"
    )


def test_features_come_from_the_extract_that_covers_the_area(extract, overpass):
    write_extract(extract)

    found = osm_features_inside(SEARCHED, {"amenity": "cafe", "shop": True})

    assert overpass == []
    assert sorted(found.geom_type) == ["Point", "Polygon"]
    assert found["amenity"].dropna().tolist() == ["cafe"]
    assert found["shop"].dropna().tolist() == ["mall"]


def test_overlapping_areas_count_a_feature_once(extract, overpass):
    write_extract(extract)

    found = osm_features_around([SEARCHED, box(7.415, 43.72, 7.455, 43.755)], {"amenity": "cafe"})

    assert len(found) == 2


@pytest.mark.parametrize(
    ("polygon", "tags"),
    [
        (box(7.45, 43.72, 7.48, 43.74), {"shop": "bakery"}),
        (SEARCHED, {"building": True}),
    ],
)
def test_overpass_answers_what_the_extract_cannot(extract, overpass, polygon, tags):
    write_extract(extract)

    osm_features_inside(polygon, tags)

    assert overpass == [tags]


def test_overpass_answers_without_an_extract(extract, overpass):
    osm_features_inside(SEARCHED, {"shop": "bakery"})

    assert overpass == [{"shop": "bakery"}]


def test_a_quote_in_a_tag_value_stays_in_the_value(extract, overpass):
    write_extract(extract)

    assert osm_features_inside(SEARCHED, {"amenity": "x') OR (1=1"}).empty
    assert osm_features_inside(SEARCHED, {"amenity": "x' OR '1'='1"}).empty
    assert overpass == []


OSM_FILE = """<osm version="0.6">
<bounds minlat="43.70" minlon="7.40" maxlat="43.76" maxlon="7.46"/>
<node id="1" lat="43.730" lon="7.420"><tag k="amenity" v="cafe"/></node>
<node id="2" lat="43.731" lon="7.421"><tag k="addr:housenumber" v="4"/></node>
<node id="3" lat="43.732" lon="7.421"/>
<node id="4" lat="43.732" lon="7.422"/>
<way id="10"><nd ref="2"/><nd ref="3"/><nd ref="4"/><nd ref="2"/><tag k="shop" v="supermarket"/></way>
<way id="11"><nd ref="1"/><nd ref="3"/><nd ref="4"/><nd ref="1"/><tag k="landuse" v="grass"/></way>
<relation id="20"><member type="way" ref="11" role="outer"/><tag k="type" v="multipolygon"/></relation>
</osm>"""


def test_an_osm_file_becomes_an_extract(extract, overpass, tmp_path):
    source = tmp_path / "region.osm"
    source.write_text(OSM_FILE)

    build_osm_extract(source, extract)

    found = osm_features_inside(SEARCHED, {"amenity": "cafe", "shop": "supermarket"})
    assert sorted(found.geom_type) == ["MultiPolygon", "Point"]
    osm_features_inside(box(7.45, 43.72, 7.48, 43.74), {"amenity": "cafe"})
    assert overpass == [{"amenity": "cafe"}]


def test_an_extract_without_all_ways_is_refused(extract, tmp_path):
    source = tmp_path / "region.osm"
    source.write_text(OSM_FILE)
    build_osm_extract(source, extract)
    footway = '<way id="12"><nd ref="1"/><nd ref="4"/><tag k="highway" v="footway"/></way>'
    longer = tmp_path / "longer.osm"
    longer.write_text(OSM_FILE.replace("<relation", f"{footway}\n<relation"))

    require_every_way(source, extract)
    with pytest.raises(RuntimeError, match="1 ways of .*longer.osm are missing"):
        require_every_way(longer, extract)


@pytest.mark.parametrize(
    ("timestamp", "expected_date"), [("2026-09-18T23:00:00Z", "2026-09-18"), (None, None)]
)
def test_the_date_in_the_header_of_an_osm_file_is_the_date_of_the_extract(
    extract, tmp_path, timestamp, expected_date
):
    source = tmp_path / "region.osm.pbf"
    header = osmium.io.Header()
    header.add_box(osmium.osm.Box(7.40, 43.70, 7.46, 43.76))
    if timestamp:
        header.set("osmosis_replication_timestamp", timestamp)
    with osmium.SimpleWriter(str(source), header=header) as writer:
        writer.add_node(osmium.osm.mutable.Node(id=1, location=(7.42, 43.73)))

    write_coverage(source, extract)

    assert osm_date_around([SEARCHED], {"amenity": "cafe"}) == expected_date
    outside = box(7.45, 43.72, 7.48, 43.74)
    assert osm_date_around([SEARCHED, outside], {"amenity": "cafe"}) is None


def test_the_site_tools_write_the_date_of_the_extract_they_counted_in(
    extract, overpass, monkeypatch
):
    write_extract(extract, osm_date="2026-09-18")
    monkeypatch.setattr(
        "src.agents.tools.trade_area.isochrone_polygons",
        lambda *_: [{"geometry": SEARCHED, "minutes": 10, "mode": "driving"}],
    )
    monkeypatch.setattr(
        "src.agents.tools.trade_area.population_inside", lambda polygon: (100, "a census")
    )
    sites = "43.73, 7.42; 43.735, 7.425"

    score_sites(
        sites=sites, criteria="competition", competition_type="cafes", output_filename="scores"
    )
    trade_area(sites=sites, competitors="cafes", anchors="", output_filename="bands")

    assert overpass == []
    for output in ("scores", "bands"):
        rows = gpd.read_file(utils.caller_outputs_dir() + f"/{output}.gpkg")
        assert set(rows["osm_date"]) == {"2026-09-18"}
        assert set(rows["competition_type"]) == {"cafes"}

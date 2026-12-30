import os
import sys
import tempfile
from pathlib import Path

from src.core import utils
from src.core.layer_files import read_layer_file

OSM_EXTRACT_DIRECTORY_NAME = "osm"
OSM_EXTRACT_NAME = "region.gpkg"
COVERAGE_LAYER = "coverage"
OSM_DATE_COLUMN = "osm_date"

# building is left out, it is most of a city's extract
TAG_KEYS = (
    "amenity",
    "highway",
    "landuse",
    "leisure",
    "natural",
    "office",
    "public_transport",
    "railway",
    "shop",
    "tourism",
    "waterway",
)
CLOSED_WAYS_THAT_ARE_AREAS = (
    "amenity,landuse,leisure,natural,office,shop,tourism,"
    "highway=platform,public_transport=platform"
)
# overpass results have no route or site relations either, which gdal puts in its other layers
FEATURE_LAYERS = ("points", "lines", "multipolygons")


def osm_extract_path() -> str:
    return os.path.join(
        utils.EXEC_DIR, OSM_EXTRACT_DIRECTORY_NAME, OSM_EXTRACT_NAME
    )


def extract_coverage(polygon, tags: dict):
    path = osm_extract_path()
    if not os.path.exists(path) or not set(tags) <= set(TAG_KEYS):
        return None
    coverage = read_layer_file(path, layer=COVERAGE_LAYER).iloc[0]
    return coverage if coverage.geometry.covers(polygon) else None


def features_in_extract(polygon, tags: dict):
    import pandas as pd

    if extract_coverage(polygon, tags) is None:
        return None

    path = osm_extract_path()
    features = pd.concat(
        [
            read_layer_file(
                path,
                layer=layer,
                bbox=polygon.bounds,
                where=_where_tagged(tags),
                fid_as_index=True,
            )
            for layer in FEATURE_LAYERS
        ],
        keys=FEATURE_LAYERS,
    )
    features["geometry"] = features.geometry.make_valid()
    return features[features.intersects(polygon)]


def _where_tagged(tags: dict) -> str:
    conditions = []
    for key, value in tags.items():
        if value is True:
            conditions.append(f'"{key}" IS NOT NULL')
            continue
        values = value if isinstance(value, list) else [value]
        quoted = ", ".join("'" + text.replace("'", "''") + "'" for text in values)
        conditions.append(f'"{key}" IN ({quoted})')
    return " OR ".join(conditions)


def _osm_date(osm_file: Path) -> str | None:
    import osmium

    with osmium.io.Reader(str(osm_file)) as reader:
        # osmium gives an empty string for a header without the field
        timestamp = reader.header().get("osmosis_replication_timestamp")
    return timestamp.split("T")[0] or None


def write_coverage(osm_file: Path, extract: Path) -> None:
    import geopandas as gpd
    import pyogrio
    from shapely.geometry import box

    # gdal takes the bounds of an osm file from its header, not from its features
    bounds = pyogrio.read_info(osm_file, layer=FEATURE_LAYERS[0])["total_bounds"]
    gpd.GeoDataFrame(
        {OSM_DATE_COLUMN: [_osm_date(osm_file)]}, geometry=[box(*bounds)], crs="EPSG:4326"
    ).to_file(extract, layer=COVERAGE_LAYER, driver="GPKG")


def _write_feature_layers(osm_file: Path, extract: Path, settings_file: Path) -> None:
    import pyogrio
    from pyogrio.raw import open_arrow, write_arrow

    # gdal spills node positions into this directory
    pyogrio.set_gdal_config_options({"CPL_TMPDIR": str(extract.parent)})
    try:
        for layer in FEATURE_LAYERS:
            with open_arrow(
                osm_file,
                layer=layer,
                where=" OR ".join(f'"{key}" IS NOT NULL' for key in TAG_KEYS),
                use_pyarrow=False,
                CONFIG_FILE=str(settings_file),
            ) as (source, features):
                write_arrow(
                    features,
                    extract,
                    layer=layer,
                    driver="GPKG",
                    geometry_name=source["geometry_name"] or "wkb_geometry",
                    geometry_type=source["geometry_type"],
                    crs=source["crs"],
                    append=extract.exists(),
                )
    finally:
        pyogrio.set_gdal_config_options({"CPL_TMPDIR": None})


def require_every_way(osm_file: Path, extract: Path) -> None:
    import osmium
    import pyogrio

    def written_ids(layer: str, column: str) -> set[int]:
        ids = pyogrio.read_dataframe(
            extract, layer=layer, columns=[column], read_geometry=False
        )[column]
        return set(ids.dropna().astype(int))

    tagged_ways = osmium.FileProcessor(str(osm_file), osmium.osm.WAY).with_filter(
        osmium.filter.KeyFilter(*TAG_KEYS)
    )
    missing = {way.id for way in tagged_ways}
    missing -= written_ids("lines", "osm_id") | written_ids("multipolygons", "osm_way_id")
    # gdal moves the tags of an outer way to its multipolygon when the relation has none
    for relation in osmium.FileProcessor(str(osm_file), osmium.osm.RELATION):
        missing -= {member.ref for member in relation.members if member.type == "w"}
    if missing:
        raise RuntimeError(
            f"{len(missing)} ways of {osm_file} are missing from the extract, "
            f"the disk of {extract.parent} may be full"
        )


def build_osm_extract(pbf: Path, destination: Path) -> None:
    layer_settings = f"osm_id=yes\nattributes=name,{','.join(TAG_KEYS)}\n"
    settings = f"closed_ways_are_polygons={CLOSED_WAYS_THAT_ARE_AREAS}\n" + "".join(
        f"[{layer}]\n{layer_settings}" for layer in FEATURE_LAYERS
    )
    with tempfile.TemporaryDirectory(dir=destination.parent) as directory:
        settings_file = Path(directory) / "osmconf.ini"
        settings_file.write_text(settings)
        unfinished = Path(directory) / OSM_EXTRACT_NAME
        _write_feature_layers(pbf, unfinished, settings_file)
        # pyogrio raises nothing after a failed spill, and the ways are then missing
        require_every_way(pbf, unfinished)
        write_coverage(pbf, unfinished)
        unfinished.replace(destination)


def main() -> None:
    pbf = Path(sys.argv[1])
    destination = Path(osm_extract_path())
    if not pbf.exists():
        print(f"no OSM extract at {pbf}, OSM features come from Overpass")
        return
    if destination.exists() and destination.stat().st_mtime > pbf.stat().st_mtime:
        print(f"{destination} is newer than {pbf}")
        return
    build_osm_extract(pbf, destination)
    print(f"wrote {destination}")


if __name__ == "__main__":
    main()

import os
import subprocess
import sys
import tempfile
from pathlib import Path

from src.core import utils
from src.core.layer_files import read_layer_file

OSM_EXTRACT_DIRECTORY_NAME = "osm"
OSM_EXTRACT_NAME = "region.gpkg"
COVERAGE_LAYER = "coverage"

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


def features_in_extract(polygon, tags: dict):
    import pandas as pd

    path = osm_extract_path()
    if not os.path.exists(path) or not set(tags) <= set(TAG_KEYS):
        return None
    coverage = read_layer_file(path, layer=COVERAGE_LAYER)
    if not coverage.geometry.iloc[0].covers(polygon):
        return None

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


def build_osm_extract(pbf: Path, destination: Path) -> None:
    import geopandas as gpd
    import pyogrio
    from shapely.geometry import box

    layer_settings = f"osm_id=yes\nattributes=name,{','.join(TAG_KEYS)}\n"
    settings = f"closed_ways_are_polygons={CLOSED_WAYS_THAT_ARE_AREAS}\n" + "".join(
        f"[{layer}]\n{layer_settings}" for layer in FEATURE_LAYERS
    )
    with tempfile.TemporaryDirectory(dir=destination.parent) as directory:
        settings_file = Path(directory) / "osmconf.ini"
        settings_file.write_text(settings)
        unfinished = Path(directory) / OSM_EXTRACT_NAME
        conversion = subprocess.run(
            [
                "ogr2ogr",
                *("-f", "GPKG", str(unfinished), str(pbf.absolute())),
                *("-oo", f"CONFIG_FILE={settings_file}"),
                *("-where", " OR ".join(f'"{key}" IS NOT NULL' for key in TAG_KEYS)),
                *FEATURE_LAYERS,
            ],
            # gdal spills node positions into the working directory
            cwd=directory,
            capture_output=True,
            text=True,
        )
        # ogr2ogr exits 0 after a failed spill, and the features are then missing
        if conversion.returncode or "ERROR" in conversion.stderr:
            raise RuntimeError(f"ogr2ogr could not read {pbf}: {conversion.stderr}")
        # gdal takes the bounds of an osm file from its header, not from its features
        bounds = pyogrio.read_info(pbf, layer=FEATURE_LAYERS[0])["total_bounds"]
        gpd.GeoDataFrame(geometry=[box(*bounds)], crs="EPSG:4326").to_file(
            unfinished, layer=COVERAGE_LAYER, driver="GPKG"
        )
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

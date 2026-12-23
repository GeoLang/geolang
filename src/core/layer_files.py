import json
import os
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

from src.core.errors import LayerFileRefused

# GDAL opens '<driver>:<path>' with that driver and no other
DRIVER_BY_SUFFIX = {".geojson": "GeoJSON", ".json": "GeoJSON", ".gpkg": "GPKG"}
SHAPEFILE_SUFFIX = ".shp"
SHAPEFILE_FIRST_BYTES = bytes.fromhex("0000270a")
LAYER_FILE_SUFFIXES = (*DRIVER_BY_SUFFIX, SHAPEFILE_SUFFIX)
RASTER_DRIVER = "GTiff"
RASTER_FILE_SUFFIXES = (".tif", ".tiff")
ATTRIBUTION_COLUMN = "ptolemy_attribution"
DATASET_COLUMN = "ptolemy_dataset_id"
SOURCE_COLUMNS = (ATTRIBUTION_COLUMN, DATASET_COLUMN)


def single_driver_source(path) -> str:
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix == SHAPEFILE_SUFFIX:
        # the shapefile driver takes no prefix
        with open(path, "rb") as file:
            if file.read(len(SHAPEFILE_FIRST_BYTES)) != SHAPEFILE_FIRST_BYTES:
                raise LayerFileRefused(f"'{path.name}' is not a shapefile")
        return str(path)
    if suffix not in DRIVER_BY_SUFFIX:
        raise LayerFileRefused(
            f"'{path.name}' is not a layer file type that can be read. "
            f"Name one of {', '.join(LAYER_FILE_SUFFIXES)}"
        )
    return f"{DRIVER_BY_SUFFIX[suffix]}:{path}"


def read_layer_file(path, **read_options):
    import geopandas as gpd

    return gpd.read_file(single_driver_source(path), **read_options)


def read_source_columns(path, layer: str | None = None):
    return read_layer_file(
        path, layer=layer, columns=list(SOURCE_COLUMNS), ignore_geometry=True
    )


def distinct_lines(row_values) -> list[str]:
    return list(dict.fromkeys(line for value in row_values for line in value.split("\n")))


def source_values(source_layers: list) -> dict[str, str]:
    values = {}
    for column in SOURCE_COLUMNS:
        lines = distinct_lines(
            row_value
            for layer in source_layers
            if layer is not None and column in layer.columns
            for row_value in layer[column].dropna().unique()
        )
        if lines:
            values[column] = "\n".join(lines)
    return values


def is_source_column(name: str) -> bool:
    # joins in geopandas, QGIS and geodukt rename the column when both layers have it
    return any(column in name for column in SOURCE_COLUMNS)


def replace_geopackage(frame, path, **write_options) -> None:
    path = Path(path)
    with tempfile.TemporaryDirectory(dir=path.parent) as directory:
        # GDAL adds a second layer to an existing GPKG and readers open the first
        unfinished = Path(directory) / path.name
        frame.to_file(unfinished, driver="GPKG", **write_options)
        os.replace(unfinished, path)


def write_derived_layer(frame, path, source_layers) -> None:
    frame = frame.drop(columns=[c for c in frame.columns if is_source_column(c)])
    replace_geopackage(frame.assign(**source_values(source_layers)), path)


def unused_column_names(names, used_names) -> list[str]:
    # GPKG column names are compared without case
    used = {name.lower() for name in used_names}
    unused = []
    for name in names:
        candidate, number = name, 2
        while candidate.lower() in used:
            candidate = f"{name}_{number}"
            number += 1
        used.add(candidate.lower())
        unused.append(candidate)
    return unused


def quoted_identifier(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def write_geopackage_source_values(path, values: dict[str, str], table: str | None) -> None:
    with closing(sqlite3.connect(path)) as geopackage:
        if table is None:
            [table] = geopackage.execute("SELECT table_name FROM gpkg_contents").fetchone()
        altered = f"ALTER TABLE {quoted_identifier(table)}"
        columns = geopackage.execute("SELECT name FROM pragma_table_info(?)", [table])
        for [name] in columns.fetchall():
            if is_source_column(name):
                geopackage.execute(f"{altered} DROP COLUMN {quoted_identifier(name)}")
        for column, value in values.items():
            # sqlite cannot run an UPDATE here, GDAL's index triggers call functions only GDAL has
            default = value.replace("'", "''")
            geopackage.execute(f"{altered} ADD COLUMN {column} TEXT DEFAULT '{default}'")
        geopackage.commit()


def write_geojson_source_values(path, values: dict[str, str]) -> None:
    collection = json.loads(Path(path).read_text(encoding="utf-8"))
    for feature in collection["features"]:
        kept = {
            name: value
            for name, value in (feature["properties"] or {}).items()
            if not is_source_column(name)
        }
        feature["properties"] = kept | values
    Path(path).write_text(json.dumps(collection, ensure_ascii=False), encoding="utf-8")


def write_source_values(path, values: dict[str, str], table: str | None = None) -> None:
    if DRIVER_BY_SUFFIX[Path(path).suffix.lower()] == "GPKG":
        write_geopackage_source_values(path, values, table)
    else:
        write_geojson_source_values(path, values)


def open_raster_file(path):
    import rasterio

    if Path(path).suffix.lower() not in RASTER_FILE_SUFFIXES:
        raise LayerFileRefused(
            f"'{Path(path).name}' is not a raster file type that can be read. "
            f"Name one of {', '.join(RASTER_FILE_SUFFIXES)}"
        )
    return rasterio.open(path, driver=RASTER_DRIVER)


def require_file_matches_suffix(path) -> None:
    name = Path(path).name
    try:
        if Path(path).suffix.lower() in RASTER_FILE_SUFFIXES:
            open_raster_file(path).close()
        else:
            read_layer_file(path, rows=1)
    except LayerFileRefused:
        raise
    except Exception as error:
        raise LayerFileRefused(
            f"'{name}' does not hold the format its suffix names: {error}"
        ) from error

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


def write_derived_layer(frame, path, source_layers) -> None:
    credits = [
        credit
        for layer in source_layers
        if layer is not None and ATTRIBUTION_COLUMN in layer.columns
        for credits_of_row in layer[ATTRIBUTION_COLUMN].dropna().unique()
        for credit in credits_of_row.split("\n")
    ]
    # joins in geopandas rename the column when both layers have it
    frame = frame.drop(columns=[c for c in frame.columns if ATTRIBUTION_COLUMN in c])
    if credits:
        frame[ATTRIBUTION_COLUMN] = "\n".join(dict.fromkeys(credits))
    frame.to_file(path, driver="GPKG")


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

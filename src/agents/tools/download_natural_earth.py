from pydantic import BaseModel, Field
from typing import Optional
import os
import tempfile
import zipfile
from pathlib import Path

from src.core.layer_files import read_layer_file, replace_geopackage
from src.core.utils import (
    natural_earth_dirs,
    natural_earth_download_directory,
    tool_output_path,
)

from ._attribute_filter import attribute_filter_mask

GPKG_EXTENSION = ".gpkg"


class DownloadNaturalEarthArgs(BaseModel):
    scale: str = Field(
        "110m", description="'10m', '50m', or '110m'."
    )
    # the name goes into the download url and into the file it is saved as, so a
    # separator in it would write the download outside the reference directory
    dataset: str = Field(
        "populated_places",
        pattern=r"^[a-z0-9_]+$",
        description=(
            "Natural Earth dataset name, e.g. 'admin_0_countries', "
            "'rivers_lake_centerlines', 'lakes', 'coastline' or 'ocean'."
        ),
    )
    filter_query: Optional[str] = Field(
        None,
        description=(
            "Column comparisons cutting the dataset to a subset, written "
            "literally, e.g. CONTINENT == 'Europe', REGION_UN == 'Americas', "
            "SUBREGION == 'Northern Europe'. Set it whenever the user asks for a "
            "regional subset: the output is then a GPKG of just those features."
        ),
    )
    output_filename: Optional[str] = Field(
        None,
        description=(
            "Name for the filtered GPKG, no directory. Only used with filter_query, "
            "and defaults to <dataset>_filtered.gpkg."
        ),
    )


# natural earth keeps rivers, lakes and coasts under physical, the rest under cultural
NATURAL_EARTH_THEMES = ("cultural", "physical")


def download_into(output_dir: str, scale: str, dataset: str) -> str | None:
    import requests

    os.makedirs(output_dir, exist_ok=True)
    for theme in NATURAL_EARTH_THEMES:
        response = requests.get(
            f"https://naturalearth.s3.amazonaws.com/{scale}_{theme}/ne_{scale}_{dataset}.zip",
            stream=True,
            timeout=60,
        )
        try:
            response.raise_for_status()
            break
        except requests.HTTPError as error:
            if error.response.status_code != 404:
                raise
    else:
        raise ValueError(f"Natural Earth has no {dataset} dataset at {scale}")

    with tempfile.TemporaryDirectory(dir=output_dir) as directory:
        zip_path = Path(directory) / "download.zip"
        with open(zip_path, "wb") as f:
            for chunk in response.iter_content(chunk_size=8192):
                f.write(chunk)

        # extractall strips absolute paths and ".." segments from member names
        extracted = Path(directory) / "extracted"
        with zipfile.ZipFile(zip_path, "r") as z:
            z.extractall(extracted)
        parts = [part for part in extracted.rglob("*") if part.is_file()]
        # a dataset is found by its .shp, so that part goes in last
        for part in sorted(parts, key=lambda part: part.suffix == ".shp"):
            destination = Path(output_dir) / part.relative_to(extracted)
            destination.parent.mkdir(parents=True, exist_ok=True)
            part.replace(destination)

    shp_path = os.path.join(output_dir, f"ne_{scale}_{dataset}.shp")
    if os.path.exists(shp_path):
        return shp_path
    for root, _, files in os.walk(output_dir):
        for f in files:
            if f.endswith(".shp") and dataset in f:
                return os.path.join(root, f)
    return None


def download_natural_earth_dataset(
    scale: str = "110m",
    dataset: str = "populated_places",
    filter_query: str = None,
    output_filename: str = None,
) -> str:
    """
    Generic Natural Earth downloader. If filter_query is provided, the downloaded
    shapefile is cut to the matching features and saved as a GPKG under outputs/.
    """
    scale = scale.lower().strip()
    if scale not in ["10m", "50m", "110m"]:
        scale = "110m"

    shapefile_name = f"ne_{scale}_{dataset}.shp"
    try:
        present = [
            path
            for directory in natural_earth_dirs(scale)
            if os.path.exists(path := os.path.join(directory, shapefile_name))
        ]
        if present:
            verb, shp_path = "Found", present[0]
        else:
            verb = "Downloaded"
            output_dir = str(natural_earth_download_directory(scale))
            shp_path = download_into(output_dir, scale, dataset)
            if not shp_path:
                return f"✅ Downloaded {scale} {dataset}, but no .shp found in {output_dir}"

        if not filter_query:
            return f"✅ {verb} {scale} {dataset} → {shp_path}"

        # Filter step

        gdf = read_layer_file(shp_path)
        try:
            filtered = gdf[attribute_filter_mask(gdf, filter_query)]
        except Exception as e:
            cols = ", ".join(gdf.columns)
            return (
                f"ERROR: filter_query {filter_query!r} failed: {e}. "
                f"Available columns: {cols}"
            )

        if len(filtered) == 0:
            return (
                f"ERROR: filter_query {filter_query!r} matched 0 features. "
                f"Sample values from likely columns: "
                f"CONTINENT={sorted(set(gdf['CONTINENT'])) if 'CONTINENT' in gdf.columns else 'N/A'}"
            )

        out_name = output_filename or f"{dataset}_filtered"
        # QGIS cannot open the layer without it
        if not out_name.endswith(GPKG_EXTENSION):
            out_name += GPKG_EXTENSION
        out_path = tool_output_path("output_filename", out_name)
        replace_geopackage(filtered, out_path)
        return (
            f"✅ {verb} {scale} {dataset} and filtered to {len(filtered)} features "
            f"with {filter_query!r} → outputs/{out_name}"
        )

    except Exception as e:
        return f"ERROR downloading {scale} {dataset}: {str(e)}"


# Required for auto-registration
TOOL_FUNCTION = download_natural_earth_dataset
TOOL_SCHEMA = DownloadNaturalEarthArgs

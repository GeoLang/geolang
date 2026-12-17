from pydantic import BaseModel, Field
from typing import Optional
from src.core.layer_files import read_layer_file
from src.core.utils import tool_input_path, tool_output_path

from ._population import GHSL_SOURCE, population_inside


class QueryZonalPopulationArgs(BaseModel):
    polygon_path: str = Field(
        ...,
        description=(
            "Polygon GPKG to sum population within, typically an isochrone. "
            "A filename in outputs/, not a path."
        ),
    )
    place_name: str = Field(
        ...,
        description="Readable label for the location, used in the output text and filename.",
    )
    ghsl_raster_path: Optional[str] = Field(
        None,
        description=(
            "A local GHS-POP GeoTIFF. Defaults to 'ghsl_pop.tif' in the user's own "
            "files or at the project root."
        ),
    )
    output_filename: Optional[str] = Field(
        None,
        description="Output name, no extension.",
    )


def query_zonal_population(
    polygon_path: str,
    place_name: str,
    ghsl_raster_path: str = None,
    output_filename: str = None,
) -> str:
    """
    Grid-based population within a polygon such as an isochrone, from the GHSL
    GHS-POP raster. Returns the total, overlaps counted once, and a per-feature
    breakdown. Without a raster WorldPop gives the total only.
    Use this when the user asks how many people live within a drive or walk
    time, or wants accurate population catchment for a service area or depot.
    """
    import traceback

    try:
        import geopandas as gpd

        poly_path = tool_input_path("polygon_path", polygon_path)

        gdf = read_layer_file(poly_path)
        if gdf.crs and gdf.crs.to_epsg() != 4326:
            gdf = gdf.to_crs("EPSG:4326")

        raster_path = (
            tool_input_path("ghsl_raster_path", ghsl_raster_path)
            if ghsl_raster_path
            else None
        )

        total, source = population_inside(gdf.union_all(), raster_path)
        if total is None:
            return (
                "No local GHSL raster found and WorldPop API returned no data. "
                "To get accurate population figures, download the GHS-POP raster "
                "(free) from https://ghsl.jrc.ec.europa.eu/ghs_pop2023.php "
                "(epoch 2020, 1km resolution) and save as ghsl_pop.tif in the "
                "project root or outputs/ directory."
            )

        if len(gdf) == 1:
            populations = [total]
        elif source == GHSL_SOURCE:
            populations = [
                population_inside(polygon, raster_path)[0] for polygon in gdf.geometry
            ]
        else:
            # worldpop takes up to 30 seconds per polygon
            populations = None

        results = gpd.GeoDataFrame(
            {"minutes": gdf["minutes"] if "minutes" in gdf.columns else gdf.index},
            geometry=gdf.geometry.values,
            crs=gdf.crs,
        )
        if populations is None:
            breakdown = "No breakdown by zone, that needs a local GHS-POP raster."
        else:
            results["population"] = populations
            zones = ", ".join(
                f"{minutes}min={population:,}"
                for minutes, population in zip(results["minutes"], populations)
            )
            breakdown = (
                f"Breakdown by zone: {zones}. Each zone counts everyone inside it, "
                "so overlapping zones add up to more than the total."
            )

        if not output_filename:
            safe = place_name.lower().replace(" ", "_").replace(",", "")[:18].strip("_")
            output_filename = f"{safe}_zonal_pop"

        # Strip .gpkg if already present to avoid double extension
        if output_filename.lower().endswith(".gpkg"):
            output_filename = output_filename[:-5]
        output_path = tool_output_path(
            "output_filename", f"{output_filename}.gpkg"
        )
        results.to_file(output_path, driver="GPKG")

        return (
            f"Population within {place_name} ({source}): total {total:,} people. "
            f"{breakdown} "
            f"Saved to outputs/{output_filename}.gpkg."
        )

    except Exception as e:
        return f"Zonal population query failed: {str(e)}\n{traceback.format_exc()}"


TOOL_FUNCTION = query_zonal_population
TOOL_SCHEMA = QueryZonalPopulationArgs

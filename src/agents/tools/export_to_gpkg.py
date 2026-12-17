from pathlib import Path
from typing import Optional

from pydantic import BaseModel, Field
from src.core.layer_files import read_layer_file
from src.core.utils import tool_input_path, tool_output_path


class ExportToGPKGArgs(BaseModel):
    dataset_path: str = Field(
        ..., description="Filename of the input shapefile or layer"
    )
    output_filename: str = Field(..., description="Output name, e.g. 'output.gpkg'")
    layer_name: Optional[str] = Field(
        None, description="Layer name inside the GPKG. Defaults to the filename."
    )


def export_to_gpkg(
    dataset_path: str,
    output_filename: str,
    layer_name: str = None,
) -> str:
    """Reliable GPKG export using GeoPandas."""

    # Ensure .gpkg extension
    if not output_filename.lower().endswith(".gpkg"):
        output_filename = output_filename + ".gpkg"
    output_path = tool_output_path("output_filename", output_filename)
    resolved = tool_input_path("dataset_path", dataset_path)
    layer_name = layer_name or Path(output_path).stem

    try:
        gdf = read_layer_file(resolved)
        # GDAL adds a second layer to an existing GPKG and readers open the first
        Path(output_path).unlink(missing_ok=True)
        gdf.to_file(output_path, driver="GPKG", layer=layer_name)
        return f"✅ Exported to GPKG successfully!\nPath: {output_path}\nFeatures: {len(gdf)}\nLayer name: {layer_name}"
    except Exception as e:
        return f"ERROR exporting to GPKG: {dataset_path}: {str(e)}"


# Required for auto-registration
TOOL_FUNCTION = export_to_gpkg
TOOL_SCHEMA = ExportToGPKGArgs

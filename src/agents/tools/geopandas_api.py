from pydantic import BaseModel, Field
from typing import Optional
from src.core.layer_files import read_layer_file
from src.core.utils import tool_input_path, tool_output_path

from ._attribute_filter import attribute_filter_mask

ALLOWED_FUNCTIONS = {"read_file", "filter"}
# the 50m world countries layer has 242 rows
READ_FILE_ROW_LIMIT = 300


class GeopandasArgs(BaseModel):
    function_name: str = Field(
        ...,
        description="One of: read_file, filter",
    )
    filter_query: Optional[str] = Field(
        None,
        description="Column comparisons for filter, e.g. CONTINENT == 'Europe'",
    )
    dataset_path: Optional[str] = Field(
        None,
        description="Filename of a layer in outputs/, user_data/ or a natural earth set",
    )
    output_path: Optional[str] = Field(
        None, description="Output filename for filter"
    )
    columns: Optional[str] = Field(
        None,
        description=(
            "read_file: comma-separated columns to return the rows of, e.g. "
            "'NAME,POP_EST'. Without it read_file returns only the column names."
        ),
    )


def geopandas_api(
    function_name: str,
    dataset_path: Optional[str] = None,
    output_path: Optional[str] = None,
    filter_query: Optional[str] = None,
    columns: Optional[str] = None,
) -> str:
    """
    Read the columns and values of a layer, or filter it by column comparisons.
    """
    kwargs = {
        k: v for k, v in locals().items() if k != "function_name" and v is not None
    }

    import os

    log = []
    log.append("=== GEOPANDAS_API EXECUTION ===")
    log.append(f"Function name: {function_name}")
    log.append(f"Arguments: {kwargs}")
    log.append(f"CWD: {os.getcwd()}")
    log.append(f"TOOL_EXEC_DIR: {os.environ.get('TOOL_EXEC_DIR', '/app/geolang')}")

    func_name = function_name.strip().split()[0]

    if func_name not in ALLOWED_FUNCTIONS:
        raise ValueError(
            f"function_name '{func_name}' is not supported, use one of {ALLOWED_FUNCTIONS}"
        )

    if func_name == "read_file" and not dataset_path:
        dataset_path = "ne_110m_populated_places.shp"
        log.append(f"Default dataset_path: {dataset_path}")

    if dataset_path:
        dataset_path = tool_input_path("dataset_path", dataset_path)

    if func_name == "filter":
        if not dataset_path:
            raise ValueError("filter needs dataset_path")
        if not filter_query:
            raise ValueError("filter needs filter_query")

        gdf = read_layer_file(dataset_path)
        log.append(f"Loaded {len(gdf)} rows, columns: {list(gdf.columns)}")
        filtered = gdf[attribute_filter_mask(gdf, filter_query)]
        log.append(f"After filter '{filter_query}': {len(filtered)} rows")

        output_name = output_path or "filtered.gpkg"
        filtered.to_file(
            tool_output_path("output_path", output_name), driver="GPKG"
        )
        log.append(f"Saved to outputs/{output_name}")
        log.append("\n=== SUCCESS ===")
        return "\n".join(log) + (
            f"\n\nRESULT: ✅ Filtered to {len(filtered)} features. "
            f"Saved to outputs/{output_name}"
        )

    gdf = read_layer_file(dataset_path)
    available = [c for c in gdf.columns if c != gdf.geometry.name]
    log.append(f"Loaded {len(gdf)} rows")
    summary = f"{len(gdf)} features. Columns: {', '.join(available)}"
    wanted = [c.strip() for c in (columns or "").split(",") if c.strip()]
    unknown = [c for c in wanted if c not in available]
    if unknown:
        raise ValueError(f"no column {', '.join(unknown)} in this file. {summary}")
    log.append("\n=== SUCCESS ===")
    if not wanted:
        return "\n".join(log) + (
            f"\n\nRESULT: {summary}. No values were read: call read_file "
            "again with columns set to the ones you need."
        )
    rows = gdf[wanted].head(READ_FILE_ROW_LIMIT).to_csv(index=False)
    cut = (
        f" Only the first {READ_FILE_ROW_LIMIT} rows are shown."
        if len(gdf) > READ_FILE_ROW_LIMIT
        else ""
    )
    return "\n".join(log) + f"\n\nRESULT: {summary}.{cut}\n{rows}"


# Required for auto-registration
TOOL_FUNCTION = geopandas_api
TOOL_SCHEMA = GeopandasArgs

from pydantic import BaseModel, Field
from typing import Literal, Optional
from src.core.layer_files import (
    read_layer_file,
    unused_column_names,
    write_derived_layer,
)
from src.core.utils import tool_input_path, tool_output_path


class AggregateByRegionArgs(BaseModel):
    regions_path: str = Field(
        ...,
        description=(
            "Polygon layer defining the regions, e.g. districts or isochrone zones. "
            "A filename in outputs/ or user_data/, not a path."
        ),
    )
    features_path: str = Field(
        ...,
        description=(
            "Layer whose values are aggregated, e.g. population points or crime "
            "incidents. A filename in outputs/ or user_data/, not a path."
        ),
    )
    agg_columns: Optional[str] = Field(
        None,
        description=(
            "Comma-separated numeric columns of features_path, e.g. "
            "'population,income'. Feature count per region if omitted."
        ),
    )
    agg_func: Literal["sum", "mean", "count", "max", "min"] = "sum"
    region_label_col: Optional[str] = Field(
        None,
        description=(
            "Column of regions_path labelling each region, e.g. 'name'. "
            "Auto-detected if omitted."
        ),
    )
    output_filename: Optional[str] = Field(
        None,
        description="Output name, no extension.",
    )


def aggregate_by_region(
    regions_path: str,
    features_path: str,
    agg_columns: str = None,
    agg_func: str = "sum",
    region_label_col: str = None,
    output_filename: str = None,
) -> str:
    """
    Count, sum, or average a numeric column of point or polygon features per
    region, such as population by district or hospitals per county.

    Returns a polygon GPKG with the aggregate as a column.
    """
    import os

    import geopandas as gpd
    import pandas as pd
    import re

    reg_full = tool_input_path("regions_path", regions_path)
    feat_full = tool_input_path("features_path", features_path)

    gdf_reg = read_layer_file(reg_full)
    gdf_feat = read_layer_file(feat_full)

    if gdf_reg.empty:
        return f"Regions layer is empty: {regions_path}"
    if gdf_feat.empty:
        return f"Features layer is empty: {features_path}"

    if gdf_reg.crs is None:
        gdf_reg = gdf_reg.set_crs("EPSG:4326")
    if gdf_feat.crs is None:
        gdf_feat = gdf_feat.set_crs("EPSG:4326")
    if gdf_feat.crs != gdf_reg.crs:
        gdf_feat = gdf_feat.to_crs(gdf_reg.crs)

    if region_label_col and region_label_col not in gdf_reg.columns:
        return (
            f"regions_path has no column '{region_label_col}'. "
            f"It carries: {', '.join(c for c in gdf_reg.columns if c != 'geometry')}."
        )

    # Auto-detect region label column
    if not region_label_col:
        for candidate in (
            "name",
            "NAME",
            "Name",
            "district",
            "borough",
            "region",
            "label",
            "admin_name",
            "ADM1",
            "NUTS_NAME",
        ):
            if candidate in gdf_reg.columns:
                region_label_col = candidate
                break
    if not region_label_col:
        # Fall back to first string column
        str_cols = gdf_reg.select_dtypes(include="object").columns.tolist()
        region_label_col = str_cols[0] if str_cols else None

    # Use centroid for non-point feature geometries for the join
    gdf_feat_join = gdf_feat.copy()
    if not gdf_feat_join.geometry.geom_type.str.contains("Point").all():
        gdf_feat_join = gdf_feat_join.copy()
        gdf_feat_join["geometry"] = gdf_feat_join.geometry.centroid

    # Spatial join: tag each feature with its region
    joined = gpd.sjoin(
        gdf_feat_join,
        gdf_reg[["geometry"]],
        how="inner",
        predicate="within",
    )

    if joined.empty:
        return (
            f"No features from '{features_path}' fall within any region in '{regions_path}'. "
            f"Check that both layers overlap geographically."
        )

    # sjoin puts the row index of the matched region in this column
    features_by_region = joined.groupby("index_right")
    feature_counts = features_by_region.size().to_frame("feature_count")
    cols = []
    missing_columns = []
    if agg_func == "count" or not agg_columns:
        aggregates = feature_counts
    else:
        requested = [c.strip() for c in agg_columns.split(",") if c.strip()]
        cols = [c for c in requested if c in gdf_feat.columns]
        missing_columns = [c for c in requested if c not in gdf_feat.columns]
        if not cols:
            available = [c for c in gdf_feat.columns if c != "geometry"]
            return (
                f"None of the requested columns ({agg_columns}) found in features layer. "
                f"Available columns: {', '.join(available[:15])}"
            )
        aggregates = pd.concat(
            [features_by_region[cols].agg(agg_func), feature_counts], axis=1
        )

    def sanitised(column) -> str:
        return re.sub(r"[^\w]", "_", str(column))[:60]

    out_gdf = gdf_reg.rename(columns=sanitised)
    aggregates.columns = unused_column_names(
        map(sanitised, aggregates.columns), out_gdf.columns
    )
    *value_columns, count_column = aggregates.columns
    out_gdf = out_gdf.join(aggregates)

    if not output_filename:
        reg_stem = os.path.splitext(os.path.basename(reg_full))[0][:16]
        feat_stem = os.path.splitext(os.path.basename(feat_full))[0][:14]
        output_filename = f"{reg_stem}_{agg_func}_{feat_stem}"
    if output_filename.lower().endswith(".gpkg"):
        output_filename = output_filename[:-5]

    output_path = tool_output_path(
        "output_filename", f"{output_filename}.gpkg"
    )
    write_derived_layer(out_gdf, output_path, [gdf_reg, gdf_feat])

    # Summary for response
    n_regions = len(out_gdf)
    regions_with_data = out_gdf[out_gdf[count_column] > 0]
    n_matched = len(regions_with_data)
    total = int(out_gdf[count_column].sum())
    top_str = ""
    if region_label_col:
        top_str = ", ".join(
            f"{row[sanitised(region_label_col)]} ({int(row[count_column])})"
            for _, row in regions_with_data.nlargest(3, count_column).iterrows()
        )

    aggregated = ", ".join(
        f"'{written}' ({agg_func} of {source})"
        for source, written in zip(cols, value_columns, strict=True)
    )
    agg_col_note = f" Aggregated column(s): {aggregated}." if aggregated else ""
    if missing_columns:
        agg_col_note += f" Not in the features layer: {', '.join(missing_columns)}."
    top_note = f" Top regions: {top_str}." if top_str else ""

    return (
        f"{agg_func.capitalize()} of features per region: {n_matched}/{n_regions} regions have data, "
        f"{total} total features matched.{agg_col_note}{top_note} "
        f"Saved to outputs/{output_filename}.gpkg. "
        f"Each region carries its feature count in '{count_column}'."
    )


TOOL_FUNCTION = aggregate_by_region
TOOL_SCHEMA = AggregateByRegionArgs

from pydantic import BaseModel, Field
from typing import Literal, Optional
from src.core.layer_files import read_layer_file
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

    Returns a polygon GPKG carrying the aggregate as an attribute of each
    region, which the Feature Info panel (Inspect on the toolbar) shows on
    click. Call emit_ui_spec after with ui_type='map'.
    """
    import os
    import traceback

    try:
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
        if agg_func == "count" or not agg_columns:
            aggregates = feature_counts
        else:
            cols = [
                c.strip()
                for c in agg_columns.split(",")
                if c.strip() and c.strip() in gdf_feat.columns
            ]
            if not cols:
                available = [c for c in gdf_feat.columns if c != "geometry"]
                return (
                    f"None of the requested columns ({agg_columns}) found in features layer. "
                    f"Available columns: {', '.join(available[:15])}"
                )
            aggregates = features_by_region[cols].agg(agg_func).join(feature_counts)

        out_gdf = gdf_reg.merge(
            aggregates, left_index=True, right_index=True, how="left"
        )

        # Sanitise column names
        out_gdf.columns = [
            re.sub(r"[^\w]", "_", str(c))[:60] if c != "geometry" else c
            for c in out_gdf.columns
        ]

        if not output_filename:
            reg_stem = os.path.splitext(os.path.basename(reg_full))[0][:16]
            feat_stem = os.path.splitext(os.path.basename(feat_full))[0][:14]
            output_filename = f"{reg_stem}_{agg_func}_{feat_stem}"
        if output_filename.lower().endswith(".gpkg"):
            output_filename = output_filename[:-5]

        output_path = tool_output_path(
            "output_filename", f"{output_filename}.gpkg"
        )
        out_gdf.to_file(output_path, driver="GPKG")

        # Summary for response
        n_regions = len(out_gdf)
        n_matched = int((out_gdf.get("feature_count", pd.Series([0])) > 0).sum())

        if "feature_count" in out_gdf.columns:
            total = int(out_gdf["feature_count"].sum())
            top3 = out_gdf.nlargest(3, "feature_count")
            if (
                region_label_col
                and re.sub(r"[^\w]", "_", str(region_label_col))[:60] in out_gdf.columns
            ):
                lbl = re.sub(r"[^\w]", "_", str(region_label_col))[:60]
                top_str = ", ".join(
                    f"{row[lbl]} ({int(row['feature_count'])})"
                    for _, row in top3.iterrows()
                    if pd.notna(row.get("feature_count"))
                )
            else:
                top_str = ""
        else:
            total = len(joined)
            top_str = ""

        agg_col_note = (
            f" Aggregated column(s): {agg_columns}."
            if agg_columns and agg_func != "count"
            else ""
        )
        top_note = f" Top regions: {top_str}." if top_str else ""

        return (
            f"{agg_func.capitalize()} of features per region: {n_matched}/{n_regions} regions have data, "
            f"{total} total features matched.{agg_col_note}{top_note} "
            f"Saved to outputs/{output_filename}.gpkg. "
            f"Each region carries 'feature_count' as an attribute."
        )

    except Exception as e:
        return f"aggregate_by_region failed: {str(e)}\n{traceback.format_exc()}"


TOOL_FUNCTION = aggregate_by_region
TOOL_SCHEMA = AggregateByRegionArgs

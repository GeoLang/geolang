from pydantic import BaseModel, Field
from typing import Optional
from src.core.layer_files import (
    is_source_column,
    read_layer_file,
    unused_column_names,
    write_derived_layer,
)
from src.core.utils import tool_input_path, tool_output_path


class SpatialJoinArgs(BaseModel):
    points_path: str = Field(
        ...,
        description=(
            "Layer whose features are tagged or filtered, usually points but any "
            "geometry works. A filename in outputs/, not a path."
        ),
    )
    polygons_path: str = Field(
        ...,
        description=(
            "Polygon layer joined against, e.g. an isochrone or admin boundary. "
            "A filename in outputs/, not a path."
        ),
    )
    how: str = Field(
        "inner",
        description=(
            "'inner' keeps only points inside a polygon; 'left' keeps every point "
            "and adds the polygon attributes, NaN where nothing matched."
        ),
    )
    output_filename: Optional[str] = Field(
        None,
        description="Output name, no extension.",
    )


def spatial_join(
    points_path: str,
    polygons_path: str,
    how: str = "inner",
    output_filename: str = None,
) -> str:
    """
    Join two layers by location: attach a polygon's attributes to the points
    inside it, or filter points to those inside a boundary. Answers questions
    like which schools fall inside the flood zone.
    """
    import os
    import re

    import geopandas as gpd

    pts_full = tool_input_path("points_path", points_path)
    poly_full = tool_input_path("polygons_path", polygons_path)

    gdf_pts = read_layer_file(pts_full)
    gdf_poly = read_layer_file(poly_full)

    if gdf_pts.empty:
        return f"Features layer is empty: {points_path}"
    if gdf_poly.empty:
        return f"Polygons layer is empty: {polygons_path}"

    # Align CRS — reproject polygons to match points
    if gdf_pts.crs is None:
        gdf_pts = gdf_pts.set_crs("EPSG:4326")
    if gdf_poly.crs is None:
        gdf_poly = gdf_poly.set_crs("EPSG:4326")
    if gdf_poly.crs != gdf_pts.crs:
        gdf_poly = gdf_poly.to_crs(gdf_pts.crs)

    how = how.lower().strip()
    if how not in ("inner", "left"):
        how = "inner"

    # Sanitise column names for GPKG (max 60 chars, no special chars)
    def sanitised(column) -> str:
        return re.sub(r"[^\w]", "_", str(column))[:60]

    points = gdf_pts.rename(columns=sanitised)
    polygon_columns = [c for c in gdf_poly.columns if c != "geometry"]
    added_columns = unused_column_names(
        map(sanitised, polygon_columns), [*points.columns, "index_right"]
    )
    polygons = gdf_poly.rename(
        columns=dict(zip(polygon_columns, added_columns, strict=True))
    )

    joined = gpd.sjoin(points, polygons, how=how, predicate="within")
    # sjoin repeats the row index of a feature for every polygon around it
    n_in = joined.index[joined["index_right"].notna()].nunique()

    joined = joined.drop(columns="index_right")

    if joined.empty:
        return (
            f"No features from '{points_path}' fall within any polygon in '{polygons_path}'. "
            f"Check that both layers overlap geographically."
        )

    # Auto-generate output filename
    if not output_filename:
        pts_stem = os.path.splitext(os.path.basename(pts_full))[0][:12]
        poly_stem = os.path.splitext(os.path.basename(poly_full))[0][:12]
        output_filename = f"{pts_stem}_in_{poly_stem}"

    if output_filename.lower().endswith(".gpkg"):
        output_filename = output_filename[:-5]

    output_path = tool_output_path(
        "output_filename", f"{output_filename}.gpkg"
    )
    write_derived_layer(joined, output_path, [gdf_pts, gdf_poly])

    n_total = len(gdf_pts)
    poly_cols = [c for c in added_columns if not is_source_column(c)][:5]

    repeated_note = (
        f"The layer has {len(joined)} rows, one for each polygon a feature is in. "
        if joined.index.has_duplicates
        else ""
    )

    return (
        f"Spatial join complete: {n_in} of {n_total} features fall within the polygon(s). "
        f"{repeated_note}"
        f"Polygon attributes added: {', '.join(poly_cols) if poly_cols else 'none'}. "
        f"Saved to outputs/{output_filename}.gpkg."
    )


TOOL_FUNCTION = spatial_join
TOOL_SCHEMA = SpatialJoinArgs

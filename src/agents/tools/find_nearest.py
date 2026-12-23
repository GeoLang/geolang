from pydantic import BaseModel, Field
from typing import Optional
from src.core.layer_files import (
    read_layer_file,
    unused_column_names,
    write_derived_layer,
)
from src.core.utils import tool_input_path, tool_output_path


class FindNearestArgs(BaseModel):
    origins_path: str = Field(
        ...,
        description=(
            "Layer whose features get neighbours found for them, e.g. your sites. "
            "A filename in outputs/ or user_data/, not a path."
        ),
    )
    targets_path: str = Field(
        ...,
        description=(
            "Layer searched for the nearest features, e.g. bus stops. "
            "A filename in outputs/ or user_data/, not a path."
        ),
    )
    k: int = Field(
        1,
        description="Nearest targets per origin, at most 10.",
    )
    max_distance_km: Optional[float] = Field(
        None,
        description=(
            "Search radius in km. Origins with no target inside it are dropped from "
            "the results."
        ),
    )
    output_filename: Optional[str] = Field(
        None,
        description="Output name, no extension.",
    )


def find_nearest(
    origins_path: str,
    targets_path: str,
    k: int = 1,
    max_distance_km: float = None,
    output_filename: str = None,
) -> str:
    """
    For each feature of the origins layer, find the k nearest features of the
    targets layer. Saves the origins as a GPKG with distance_m and the target's
    attributes added. Distances are straight-line metres after projection, not
    travel distances.
    """
    import os
    import re

    import numpy as np
    from scipy.spatial import cKDTree

    origins = read_layer_file(tool_input_path("origins_path", origins_path))
    targets = read_layer_file(tool_input_path("targets_path", targets_path))
    origins = origins.set_crs("EPSG:4326") if origins.crs is None else origins
    targets = targets.set_crs("EPSG:4326") if targets.crs is None else targets
    origins = origins[~(origins.geometry.isna() | origins.geometry.is_empty)]
    targets = targets[~(targets.geometry.isna() | targets.geometry.is_empty)]
    if origins.empty:
        raise ValueError(f"no feature in {origins_path} has a geometry")
    if targets.empty:
        raise ValueError(f"no feature in {targets_path} has a geometry")

    metric_crs = origins.estimate_utm_crs()
    origin_points = origins.to_crs(metric_crs).geometry.centroid
    target_points = targets.to_crs(metric_crs).geometry.centroid
    k = max(1, min(k, 10))
    # scipy answers a list of ranks with one column per rank, and inf where there is no match
    distances, target_rows = cKDTree(
        np.column_stack([target_points.x, target_points.y])
    ).query(
        np.column_stack([origin_points.x, origin_points.y]),
        k=list(range(1, k + 1)),
        distance_upper_bound=max_distance_km * 1000 if max_distance_km else np.inf,
    )
    matched_rows, matched_ranks = np.nonzero(np.isfinite(distances))
    if not len(matched_rows):
        return (
            f"No feature of {targets_path} is within {max_distance_km}km of any "
            f"feature of {origins_path}, so nothing was saved."
        )

    nearest = (
        targets.drop(columns=targets.geometry.name)
        .iloc[target_rows[matched_rows, matched_ranks]]
        .reset_index(drop=True)
        .add_prefix("nearest_")
    )
    matched_distances = distances[matched_rows, matched_ranks]
    nearest["distance_m"] = matched_distances.round(1)
    nearest["distance_km"] = (matched_distances / 1000).round(3)

    def sanitised(column) -> str:
        return re.sub(r"[^\w]", "_", str(column))[:60]

    result = (
        origins.iloc[matched_rows]
        .reset_index(drop=True)
        .to_crs("EPSG:4326")
        .rename(columns=sanitised)
    )
    nearest.columns = unused_column_names(map(sanitised, nearest.columns), result.columns)
    result = result.join(nearest)

    if not output_filename:
        origins_stem = os.path.splitext(os.path.basename(origins_path))[0][:14]
        targets_stem = os.path.splitext(os.path.basename(targets_path))[0][:14]
        output_filename = f"{origins_stem}_near_{targets_stem}"
    if output_filename.lower().endswith(".gpkg"):
        output_filename = output_filename[:-5]
    write_derived_layer(
        result,
        tool_output_path("output_filename", f"{output_filename}.gpkg"),
        [origins, targets],
    )

    matched_origins = len(set(matched_rows))
    unmatched = len(origins) - matched_origins
    unmatched_note = (
        f" {unmatched} origins have no target within {max_distance_km}km and were left out."
        if unmatched
        else ""
    )
    return (
        f"Found the nearest {os.path.splitext(os.path.basename(targets_path))[0]} for "
        f"{matched_origins} origins (k={k}). Distances: min "
        f"{matched_distances.min() / 1000:.2f}km, avg {matched_distances.mean() / 1000:.2f}km, "
        f"max {matched_distances.max() / 1000:.2f}km.{unmatched_note} "
        f"Each row has its distance in '{nearest.columns[-2]}' and "
        f"'{nearest.columns[-1]}'. Saved to outputs/{output_filename}.gpkg."
    )


TOOL_FUNCTION = find_nearest
TOOL_SCHEMA = FindNearestArgs

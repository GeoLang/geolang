from pydantic import BaseModel, Field
from typing import Optional
from src.core.layer_files import (
    read_layer_file,
    unused_column_names,
    write_derived_layer,
)
from src.core.utils import tool_input_path, tool_output_path

from ._nearest_by_road import nearest_by_road
from ._travel_modes import TravelMode


class FindNearestArgs(BaseModel):
    origins_path: str = Field(
        ...,
        description=(
            "Layer to find neighbours for, e.g. your sites. "
            "A filename, not a path."
        ),
    )
    targets_path: str = Field(
        ...,
        description=(
            "Layer to search, e.g. bus stops. "
            "A filename, not a path."
        ),
    )
    k: int = Field(
        1,
        description="Nearest targets per origin, at most 10.",
    )
    max_distance_km: Optional[float] = Field(
        None,
        description=(
            "Search radius in km. Origins with no target inside it are dropped."
        ),
    )
    output_filename: Optional[str] = Field(
        None,
        description="No extension.",
    )
    travel_mode: Optional[TravelMode] = Field(
        None,
        description="By road. Straight line if omitted.",
    )


def straight_line_matches(origins, targets, k: int, max_distance_km: float | None):
    import numpy as np
    import pandas as pd
    from scipy.spatial import cKDTree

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
    metres = distances[matched_rows, matched_ranks]
    return pd.DataFrame(
        {
            "origin_row": matched_rows,
            "target_row": target_rows[matched_rows, matched_ranks],
            "distance_m": metres.round(1),
            "distance_km": (metres / 1000).round(3),
        }
    )


def find_nearest(
    origins_path: str,
    targets_path: str,
    k: int = 1,
    max_distance_km: float = None,
    output_filename: str = None,
    travel_mode: str = None,
) -> str:
    """
    For each feature of the origins layer, find the k nearest features of the
    targets layer in a straight line, or the nearest one by road. Saves the origins
    as a GPKG with the distance or travel time and the target's attributes added.
    """
    import os
    import re

    if travel_mode and (k > 1 or max_distance_km):
        return "ERROR: travel_mode finds the one nearest target, without k or max_distance_km."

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

    matches = (
        nearest_by_road(origins, targets, travel_mode)
        if travel_mode
        else straight_line_matches(origins, targets, k, max_distance_km)
    )
    if matches.empty:
        reason = (
            f"reaches one of {targets_path} by road"
            if travel_mode
            else f"has one of {targets_path} within {max_distance_km}km"
        )
        return f"No feature of {origins_path} {reason}, so nothing was saved."

    measures = matches.drop(columns=["origin_row", "target_row"])
    nearest = (
        targets.drop(columns=targets.geometry.name)
        .iloc[matches["target_row"]]
        .reset_index(drop=True)
        .add_prefix("nearest_")
        .join(measures)
    )

    def sanitised(column) -> str:
        return re.sub(r"[^\w]", "_", str(column))[:60]

    result = (
        origins.iloc[matches["origin_row"]]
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

    matched_origins = matches["origin_row"].nunique()
    unmatched = len(origins) - matched_origins
    unmatched_reason = (
        "reach no target by road" if travel_mode else f"have no target within {max_distance_km}km"
    )
    unmatched_note = (
        f" {unmatched} origins {unmatched_reason} and were left out." if unmatched else ""
    )
    label, unit = ("Travel times", " min") if travel_mode else ("Distances", "km")
    measured = measures.iloc[:, -1]
    columns = " and ".join(f"'{name}'" for name in nearest.columns[-len(measures.columns) :])
    return (
        f"Found the nearest {os.path.splitext(os.path.basename(targets_path))[0]} for "
        f"{matched_origins} origins (k={k}). {label}: min {measured.min():.2f}{unit}, "
        f"avg {measured.mean():.2f}{unit}, max {measured.max():.2f}{unit}.{unmatched_note} "
        f"Each row has it in {columns}. Saved to outputs/{output_filename}.gpkg."
    )


TOOL_FUNCTION = find_nearest
TOOL_SCHEMA = FindNearestArgs

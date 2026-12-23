import re
from typing import Literal

from pydantic import BaseModel, Field

from src.core.layer_files import read_layer_file, replace_geopackage
from src.core.utils import tool_input_path, tool_output_path

from ._statistics import (
    SIGNIFICANCE_LEVEL,
    UNSHADED_COLOR,
    StatisticsRefused,
    describe_left_out,
    feature_locations,
    in_longitude_latitude,
    number_column,
    run_statistics,
)

SHADED_COLUMNS = {
    "local_morans_i": "local_moran_class",
    "getis_ord_gi_star": "gi_star_significant_z",
}


class SpatialAutocorrelationArgs(BaseModel):
    input_path: str = Field(
        ...,
        description="Layer filename in outputs/ or user_data/, not a path.",
    )
    value: str = Field(..., description="Number column to test.")
    method: Literal["morans_i", "local_morans_i", "getis_ord_gi_star"] = Field(
        "getis_ord_gi_star",
        description=(
            "'getis_ord_gi_star' maps hot and cold spots, 'local_morans_i' "
            "clusters and outliers, 'morans_i' gives one figure, no map."
        ),
    )
    neighbours: int = Field(
        8, ge=1, description="Nearest features compared."
    )
    output_filename: str | None = Field(
        None, description="Output name, no extension."
    )


def describe_moran(value: str, moran: dict) -> str:
    numbers = f"Moran's I {moran['i']:.3f}, z {moran['z']:.2f}, p {moran['p']:.3g}"
    if moran["p"] >= SIGNIFICANCE_LEVEL:
        return f"{value} has no significant pattern in space ({numbers})."
    likeness = "similar" if moran["z"] > 0 else "different"
    return f"Nearby features have {likeness} {value} ({numbers})."


def describe_significant(report: dict) -> str:
    if report["method"] == "local_morans_i":
        counts = (
            f"{report['high_high_count']} high values near high values (high-high), "
            f"{report['low_low_count']} low near low (low-low), "
            f"{report['high_low_count']} high near low (high-low), "
            f"{report['low_high_count']} low near high (low-high)"
        )
    else:
        counts = (
            f"{report['hot_spot_count']} features in hot spots, "
            f"{report['cold_spot_count']} in cold spots"
        )
    return (
        f"Significant at 0.05 after correcting for testing every feature: {counts}. "
        f"{report['uncorrected_significant_count']} features have p at or below 0.05 "
        "before the correction."
    )


def spatial_autocorrelation(
    input_path: str,
    value: str,
    method: str = "getis_ord_gi_star",
    neighbours: int = 8,
    output_filename: str | None = None,
) -> str:
    """Find where high or low values of a number column cluster: hot spots, cold
    spots and outliers. For groups of nearby points use cluster_points."""
    layer = in_longitude_latitude(
        read_layer_file(tool_input_path("input_path", input_path))
    )
    try:
        result = run_statistics(
            {
                "method": method,
                "neighbours": {"nearest": neighbours},
                "locations": feature_locations(layer),
                "value": number_column(layer, value),
            }
        )
    except StatisticsRefused as refusal:
        return f"ERROR: {refusal}"
    report = result["report"]
    left_out = describe_left_out(report)
    if method == "morans_i":
        return describe_moran(value, report["moran"]) + left_out

    for column in result["columns"]:
        layer[column["name"]] = column["values"]
    default_stem = re.sub(r"[^\w]", "_", f"{value}_{method}")
    stem = (output_filename or default_stem).removesuffix(".gpkg")
    replace_geopackage(layer, tool_output_path("output_filename", f"{stem}.gpkg"))

    shaded = SHADED_COLUMNS[method]
    has_significant = any(
        column["name"] == shaded and any(found is not None for found in column["values"])
        for column in result["columns"]
    )
    entry = f"Clusters|outputs/{stem}.gpkg|{UNSHADED_COLOR}"
    if has_significant:
        entry += f"|{shaded}"
    return (
        f"{describe_significant(report)}{left_out} Saved to outputs/{stem}.gpkg. "
        f"Show it with the emit_ui_spec layer entry '{entry}'. "
        "Features that are not significant are drawn gray."
    )


TOOL_FUNCTION = spatial_autocorrelation
TOOL_SCHEMA = SpatialAutocorrelationArgs

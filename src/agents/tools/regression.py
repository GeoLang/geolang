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
    number_columns,
    require_columns,
    run_statistics,
)

# the limits in the Esri documentation for redundant variables
VIF_LIMIT = 7.5
CONDITION_NUMBER_LIMIT = 30


class RegressionArgs(BaseModel):
    input_path: str = Field(..., description="Layer filename.")
    dependent: str = Field(..., description="Number column to explain.")
    explanatory: list[str] = Field(..., description="Columns that may explain it.")
    model: Literal["ols", "gwr"] = Field(
        "ols", description="'gwr' maps how each effect varies by place."
    )
    categories: list[str] = Field([], description="Number columns that are codes.")
    kernel: Literal["bisquare", "gaussian"] = "bisquare"
    bandwidth_kind: Literal["adaptive", "fixed"] = "adaptive"
    bandwidth: float | None = Field(
        None, description="Features, or meters if fixed. Omit to search."
    )
    criterion: Literal["aicc", "cross_validation"] = "aicc"
    output_filename: str | None = None


def explanatory_column(layer, name: str, categories: list[str]) -> dict:
    if name in number_columns(layer) and name not in categories:
        return number_column(layer, name)
    values = layer[name]
    return {
        "name": name,
        "categories": [
            None if is_missing else str(value)
            for value, is_missing in zip(values.tolist(), values.isna())
        ],
    }


def describe_residuals(moran: dict) -> str:
    if moran["p"] >= SIGNIFICANCE_LEVEL:
        return "The residuals have no significant pattern in space."
    pattern = "clustered" if moran["z"] > 0 else "unlike their neighbours"
    return (
        f"The residuals are {pattern} (Moran's I {moran['i']:.3f}, p {moran['p']:.3g})."
    )


def describe_ols(report: dict) -> list[str]:
    lines = []
    for variable in report["variables"]:
        line = (
            f"{variable['name']}: coefficient {variable['coefficient']:.4g}, "
            f"p {variable['p']:.3g}"
        )
        if variable["robust_p"] is not None:
            line += f", robust p {variable['robust_p']:.3g}"
        lines.append(line)
    lines.append(
        f"R² {report['r_squared']:.3f}, adjusted {report['adjusted_r_squared']:.3f}, "
        f"AICc {report['aicc']:.2f}."
    )
    if report["koenker_p"] < SIGNIFICANCE_LEVEL:
        lines.append("The spread of the residuals varies, so use the robust p values.")
    redundant = [
        variable["name"]
        for variable in report["variables"]
        if variable["vif"] is not None and variable["vif"] > VIF_LIMIT
    ]
    if redundant:
        lines.append(
            f"{', '.join(redundant)} repeat what other variables give (VIF above "
            f"{VIF_LIMIT}), so remove one."
        )
    return lines


def describe_gwr(report: dict) -> list[str]:
    lines = [
        f"{variable['name']}: local coefficient {variable['minimum_coefficient']:.4g} to "
        f"{variable['maximum_coefficient']:.4g}, median {variable['median_coefficient']:.4g}, "
        f"significant at {variable['significant_count']} of {report['feature_count']} features"
        for variable in report["variables"]
    ]
    reach = (
        f"{report['bandwidth']:.0f} features"
        if report["bandwidth_kind"] == "adaptive"
        else f"{report['bandwidth'] / 1000:.4g} km"
    )
    lines.append(
        f"Bandwidth {reach}, R² {report['r_squared']:.3f}, AICc {report['aicc']:.2f}. "
        f"Significant means |t| is at or above {report['critical_t']:.2f}, corrected for "
        "testing every feature."
    )
    search = report["bandwidth_search"]
    if search and search["is_near_upper_limit"]:
        lines.append(
            "The best bandwidth covers the whole area, so OLS describes this data as well as GWR."
        )
    if report["high_condition_number_count"]:
        lines.append(
            f"{report['high_condition_number_count']} features have a condition number above "
            f"{CONDITION_NUMBER_LIMIT}, so their coefficients are unreliable."
        )
    if report["high_vif_count"]:
        lines.append(
            f"{report['high_vif_count']} features have variables that repeat each other "
            f"(VIF above {VIF_LIMIT}), so remove one."
        )
    return lines


def significant_columns(result: dict) -> list[str]:
    # the viewer shades a column only when it has two values
    return [
        column["name"]
        for column in result["columns"]
        if column["name"].startswith("gwr_significant_")
        and column["name"] != "gwr_significant_intercept"
        and len({value for value in column["values"] if value is not None}) >= 2
    ]


def regression(
    input_path: str,
    dependent: str,
    explanatory: list[str],
    model: str = "ols",
    categories: list[str] | None = None,
    kernel: str = "bisquare",
    bandwidth_kind: str = "adaptive",
    bandwidth: float | None = None,
    criterion: str = "aicc",
    output_filename: str | None = None,
) -> str:
    """Test which columns explain a number column, and map where they do."""
    layer = in_longitude_latitude(
        read_layer_file(tool_input_path("input_path", input_path))
    )
    try:
        require_columns(layer, [dependent, *explanatory])
        request = {
            "method": model,
            # geodukt refuses a layer where every feature is a neighbour of every other
            "neighbours": {"nearest": max(1, min(8, len(layer) // 4))},
            "locations": feature_locations(layer),
            "dependent": number_column(layer, dependent),
            "explanatory": [
                explanatory_column(layer, name, categories or [])
                for name in explanatory
            ],
        }
        if model == "gwr":
            request |= {
                "kernel": kernel,
                "bandwidth_kind": bandwidth_kind,
                "bandwidth": {"search": criterion}
                if bandwidth is None
                else {"given": bandwidth},
            }
        result = run_statistics(request)
    except StatisticsRefused as refusal:
        return f"ERROR: {refusal}"

    report = result["report"]
    for column in result["columns"]:
        layer[column["name"]] = column["values"]
    stem = (
        output_filename or re.sub(r"[^\w]", "_", f"{dependent}_{model}")
    ).removesuffix(".gpkg")
    replace_geopackage(layer, tool_output_path("output_filename", f"{stem}.gpkg"))

    lines = describe_ols(report) if model == "ols" else describe_gwr(report)
    lines += [
        f"The {item['column']} coefficients are differences from {item['reference']}."
        for item in report["category_references"]
    ]
    lines.append(describe_residuals(report["residual_moran"]) + describe_left_out(report))
    maps = significant_columns(result)
    shaded = [*maps, f"{model}_standardized_residual"][0]
    lines.append(
        f"Saved to outputs/{stem}.gpkg. Show it with the emit_ui_spec layer entry "
        f"'Regression|outputs/{stem}.gpkg|{UNSHADED_COLOR}|{shaded}'."
    )
    if maps:
        lines.append(
            f"Columns to shade by, one per variable: {', '.join(maps)}. Features where the "
            "variable is not significant are drawn gray."
        )
    return "\n".join(lines)


TOOL_FUNCTION = regression
TOOL_SCHEMA = RegressionArgs

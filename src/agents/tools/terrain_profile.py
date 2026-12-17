from pydantic import BaseModel, Field
from typing import Optional
from src.core.place_lookup import geocode_point, place_not_found
from src.core.utils import tool_output_path


class TerrainProfileArgs(BaseModel):
    start_place: str = Field(
        ...,
        description="Start of the profile: a place name or 'lat,lon', e.g. '56.82,-5.11'.",
    )
    end_place: str = Field(
        ...,
        description="End of the profile: a place name or 'lat,lon'.",
    )
    n_samples: int = Field(
        50,
        description=(
            "Elevation samples along the transect, 10 to 100. More is smoother and "
            "slower."
        ),
    )
    output_filename: Optional[str] = Field(
        None,
        description="Output PNG name, no extension.",
    )


def terrain_profile(
    start_place: str,
    end_place: str,
    n_samples: int = 50,
    output_filename: str = None,
) -> str:
    """
    Elevation cross-section between two locations, sampled from the SRTM 90m
    grid along the straight line between them and plotted as an area chart.
    Returns a PNG chart. Call emit_ui_spec after with ui_type='image'.
    """
    import re

    import requests
    import numpy as np
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import matplotlib.ticker as ticker

    import re as _re2

    _cm1 = _re2.match(
        r"^\s*(-?\d+\.?\d*)[,\s]+(-?\d+\.?\d*)\s*$", start_place.strip()
    )
    start = (
        (float(_cm1.group(1)), float(_cm1.group(2)))
        if _cm1
        else geocode_point(start_place)
    )
    _cm2 = _re2.match(
        r"^\s*(-?\d+\.?\d*)[,\s]+(-?\d+\.?\d*)\s*$", end_place.strip()
    )
    end = (
        (float(_cm2.group(1)), float(_cm2.group(2)))
        if _cm2
        else geocode_point(end_place)
    )
    for name, point in ((start_place, start), (end_place, end)):
        if point is None:
            return place_not_found(name)
    lat1, lon1 = start
    lat2, lon2 = end

    n_samples = max(10, min(100, int(n_samples)))

    # Build sample points along the great-circle transect
    lats = np.linspace(lat1, lat2, n_samples)
    lons = np.linspace(lon1, lon2, n_samples)

    # Query OpenTopoData in one batch (max 100 per request)
    locs = "|".join(f"{la:.6f},{lo:.6f}" for la, lo in zip(lats, lons))
    url = f"https://api.opentopodata.org/v1/srtm90m?locations={locs}"
    resp = requests.get(url, timeout=30)
    resp.raise_for_status()
    data = resp.json()

    if data.get("status") != "OK":
        raise ValueError(f"OpenTopoData answered {data.get('status', 'unknown')}")

    # opentopodata answers null where SRTM has no tile, float turns None into nan
    elev_arr = np.array([r["elevation"] for r in data["results"]], dtype=float)
    measured = elev_arr[~np.isnan(elev_arr)]
    if not len(measured):
        raise ValueError(
            f"no elevation between {start_place} and {end_place}: SRTM covers land "
            "between 60 degrees south and 60 degrees north"
        )
    steps = np.diff(measured)
    climb = float(steps[steps > 0].sum())
    descent = float(np.abs(steps[steps < 0]).sum())

    # Compute approximate distance along the transect
    import math as _math

    _dLat = _math.radians(lat2 - lat1)
    _dLon = _math.radians(lon2 - lon1)
    _a = (
        _math.sin(_dLat / 2) ** 2
        + _math.cos(_math.radians(lat1))
        * _math.cos(_math.radians(lat2))
        * _math.sin(_dLon / 2) ** 2
    )
    total_km = 6371.0 * 2 * _math.atan2(_math.sqrt(_a), _math.sqrt(1 - _a))
    distances = np.linspace(0, total_km, len(elev_arr))

    elev_min = float(measured.min())
    elev_max = float(measured.max())
    elev_mean = float(measured.mean())

    def elevation_text(elevation):
        return "no data" if np.isnan(elevation) else f"{elevation:.0f}m"

    # ── Plot ────────────────────────────────────────────────────────────
    fig, ax = plt.subplots(figsize=(10, 4), facecolor="#0f1117")
    ax.set_facecolor("#1a1d2e")

    # Filled area under profile
    ax.fill_between(
        distances, elev_min - 10, elev_arr, color="#3b82f6", alpha=0.3, zorder=2
    )
    ax.plot(distances, elev_arr, color="#60a5fa", linewidth=1.8, zorder=3)

    # Start / end markers
    ax.scatter(
        [distances[0]],
        [elev_arr[0]],
        color="#10b981",
        s=60,
        zorder=5,
        label=f"Start: {start_place[:30]} ({elevation_text(elev_arr[0])})",
    )
    ax.scatter(
        [distances[-1]],
        [elev_arr[-1]],
        color="#f59e0b",
        s=60,
        zorder=5,
        label=f"End: {end_place[:30]} ({elevation_text(elev_arr[-1])})",
    )

    # Peak marker
    peak_idx = int(np.nanargmax(elev_arr))
    ax.scatter(
        [distances[peak_idx]],
        [elev_arr[peak_idx]],
        color="#ef4444",
        marker="^",
        s=80,
        zorder=6,
        label=f"Peak: {elev_max:.0f}m",
    )

    ax.set_ylim(max(0, elev_min - 50), elev_max + 80)
    ax.set_xlim(0, total_km)
    ax.set_xlabel("Distance (km)", color="#94a3b8", fontsize=9)
    ax.set_ylabel("Elevation (m)", color="#94a3b8", fontsize=9)
    ax.tick_params(colors="#475569", labelsize=8)
    for spine in ax.spines.values():
        spine.set_edgecolor("#2d3148")

    title = f"Terrain Profile: {start_place[:25]} → {end_place[:25]}"
    ax.set_title(title, color="#e2e8f0", fontsize=11, fontweight="bold", pad=10)

    stats_text = (
        f"Total distance: {total_km:.1f}km  |  "
        f"Min: {elev_min:.0f}m  Max: {elev_max:.0f}m  Mean: {elev_mean:.0f}m  |  "
        f"Gain: {climb:.0f}m  Loss: {descent:.0f}m"
    )
    ax.text(
        0.5,
        -0.18,
        stats_text,
        transform=ax.transAxes,
        ha="center",
        fontsize=7.5,
        color="#64748b",
    )

    ax.legend(
        loc="upper right",
        fontsize=7.5,
        facecolor="#1a1d2e",
        edgecolor="#2d3148",
        labelcolor="#94a3b8",
    )
    ax.yaxis.set_major_formatter(ticker.FuncFormatter(lambda x, _: f"{x:.0f}m"))
    ax.xaxis.set_major_formatter(ticker.FuncFormatter(lambda x, _: f"{x:.1f}km"))

    ax.grid(True, color="#2d3148", linewidth=0.5, alpha=0.7)
    plt.tight_layout(rect=[0, 0.05, 1, 1])

    # Save
    if not output_filename:
        safe_start = re.sub(r"[^\w]", "_", start_place.lower())[:12].strip("_")
        safe_end = re.sub(r"[^\w]", "_", end_place.lower())[:12].strip("_")
        output_filename = f"profile_{safe_start}_to_{safe_end}"
    if output_filename.lower().endswith(".png"):
        output_filename = output_filename[:-4]

    out_path = tool_output_path("output_filename", f"{output_filename}.png")
    fig.savefig(
        out_path, dpi=150, bbox_inches="tight", facecolor=fig.get_facecolor()
    )
    plt.close(fig)

    # Also save sample points as GPKG for reference
    try:
        import geopandas as gpd
        from shapely.geometry import Point, LineString

        pts_gdf = gpd.GeoDataFrame(
            [
                {
                    "distance_km": round(float(d), 3),
                    "elevation_m": round(float(e), 1),
                    "geometry": Point(lo, la),
                }
                for d, e, la, lo in zip(distances, elev_arr, lats, lons)
            ],
            crs="EPSG:4326",
        )
        line_gdf = gpd.GeoDataFrame(
            [
                {
                    "from": start_place,
                    "to": end_place,
                    "distance_km": round(total_km, 2),
                    "elev_min_m": round(elev_min, 1),
                    "elev_max_m": round(elev_max, 1),
                    "geometry": LineString(zip(lons, lats)),
                }
            ],
            crs="EPSG:4326",
        )
        pts_gdf.to_file(out_path.replace(".png", "_points.gpkg"), driver="GPKG")
        line_gdf.to_file(out_path.replace(".png", "_line.gpkg"), driver="GPKG")
    except Exception:
        pass

    samples_without_elevation = len(elev_arr) - len(measured)
    gap_note = (
        f"{samples_without_elevation} samples have no SRTM elevation and are left as "
        "gaps. "
        if samples_without_elevation
        else ""
    )
    return (
        f"Terrain profile from '{start_place}' to '{end_place}': "
        f"{total_km:.1f}km transect, {n_samples} samples. "
        f"Elevation — min: {elev_min:.0f}m, max: {elev_max:.0f}m, mean: {elev_mean:.0f}m, "
        f"gain: {climb:.0f}m, loss: {descent:.0f}m. {gap_note}"
        f"Saved to outputs/{output_filename}.png. "
        f"Call emit_ui_spec with ui_type='image', image_path='outputs/{output_filename}.png'."
    )


TOOL_FUNCTION = terrain_profile
TOOL_SCHEMA = TerrainProfileArgs
TOOL_SUPERSEDED_BY = ("analysis.terrain_profile", "analysis.cross_section")

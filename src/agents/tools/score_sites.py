from pydantic import BaseModel, Field
from typing import Optional
from src.core.geodesic import circle_around, percent_covered
from src.core.layer_files import read_layer_file, write_derived_layer
from src.core.utils import tool_input_path, tool_output_path

from ._isochrones import isochrone_polygons
from ._osm_features import osm_date_around, osm_features_around
from ._osm_tags import features_matching_tags, merge_tags, tags_for_category
from ._population import population_inside
from ._sites import resolve_sites
from ._travel_modes import TravelMode


class ScoreSitesArgs(BaseModel):
    sites: Optional[str] = Field(
        None,
        description=(
            "Site names to evaluate, each geocoded, separated by semicolons and not "
            "commas: 'Shoreditch London; Brixton London'. A 'lat, lon' pair is taken "
            "as coordinates. Give this or sites_path, not both."
        ),
    )
    sites_path: Optional[str] = Field(
        None,
        description=(
            "The sites as a layer instead, a filename in outputs/ or user_data/ and "
            "not a path. Points or polygons, one site per feature. Use this when the "
            "user uploaded or exported their candidate sites, and call "
            "list_user_datasets to learn the filename."
        ),
    )
    name_column: Optional[str] = Field(
        None,
        description=(
            "Column of sites_path holding each site's name. Tries name, site, site name, "
            "label and address when omitted."
        ),
    )
    criteria: str = Field(
        "population,amenities,transport,flood_risk,green_space",
        description=(
            "Comma-separated, measured inside the travel time when minutes is given, "
            "else within the distance shown: population (2km), amenities (1km), "
            "transport (stops, 1km), green_space (share, 1km), "
            "competition (1km, fewer scores higher), flood_risk (site elevation)"
        ),
    )
    weights: Optional[str] = Field(
        None,
        description=(
            "Comma-separated, in criteria order. Required when the user says what "
            "matters most: 'A matters most, then B, then C' is '3,2,1'. Equal if omitted."
        ),
    )
    minutes: Optional[int] = Field(
        None,
        gt=0,
        description=(
            "Travel time, set whenever the user gives one ('a 10 minute drive')."
        ),
    )
    travel_mode: TravelMode = "driving"
    competition_type: Optional[str] = Field(
        None,
        description=(
            "What counts as competition, in download_osm_data syntax, e.g. "
            "'supermarkets' or 'amenity=cafe'. Only for the competition criterion."
        ),
    )
    competitors_path: Optional[str] = Field(
        None,
        description=(
            "The user's own competitor layer to count instead, a filename in outputs/ "
            "or user_data/ and not a path. Give this or competition_type, not both."
        ),
    )
    output_filename: Optional[str] = Field(
        None,
        description="Output name, no extension.",
    )


OPENTOPODATA_MAX_LOCATIONS = 100

# used when no travel time is given
SITE_RADIUS_M = 1000
POPULATION_RADIUS_M = 2000

CRITERIA = (
    "population",
    "amenities",
    "transport",
    "flood_risk",
    "green_space",
    "competition",
)

AMENITY_TAGS = {"amenity": ["cafe", "restaurant", "bar"], "shop": True}
TRANSPORT_TAGS = {
    "highway": "bus_stop",
    "public_transport": True,
    "railway": ["station", "halt"],
}
GREEN_SPACE_TAGS = {
    "landuse": ["grass", "forest", "meadow"],
    "leisure": ["park", "garden", "nature_reserve"],
}

FIGURE_FORMATS = {"green_space": "{:,.1f}%", "flood_risk": "{:,.0f} m"}
COUNT_FORMAT = "{:,.0f}"


def _travel_time_areas(
    site_list: list[dict], travel_mode: str, minutes: int
) -> list | str:
    areas = []
    for site in site_list:
        rings = isochrone_polygons(
            site["lat"], site["lon"], travel_mode, [minutes], "auto"
        )
        if isinstance(rings, str):
            return rings
        if not rings:
            return (
                f"No {minutes} minute {travel_mode} area came back for {site['name']}, "
                "so the sites could not be compared and nothing was saved."
            )
        areas.append(rings[0]["geometry"])
    return areas


def score_sites(
    sites: str = None,
    sites_path: str = None,
    name_column: str = None,
    criteria: str = "population,amenities,transport,flood_risk,green_space",
    weights: str = None,
    minutes: int = None,
    travel_mode: str = "driving",
    competition_type: str = None,
    competitors_path: str = None,
    output_filename: str = None,
) -> str:
    """
    Rank locations against weighted criteria, scored 0-100 and saved as a
    point GPKG with a comparison table. Use this when the user wants to compare
    or rank sites, or find the best location on several factors.
    """

    import requests
    import geopandas as gpd
    import numpy as np
    from shapely.geometry import Point

    if competition_type and competitors_path:
        return (
            "Give either competition_type (an OSM category) or competitors_path "
            "(your own layer), not both."
        )

    resolved_sites = resolve_sites(sites, sites_path, name_column)
    if isinstance(resolved_sites, str):
        return resolved_sites
    site_list = resolved_sites.sites
    if len(site_list) < 2:
        return "Provide at least 2 site names, separated by semicolons (;)."

    criteria_list = [c.strip().lower() for c in criteria.split(",") if c.strip()]
    if not criteria_list:
        return "No valid criteria provided."
    unknown_criteria = [c for c in criteria_list if c not in CRITERIA]
    if unknown_criteria:
        return (
            f"No such criteria: {', '.join(unknown_criteria)}. "
            f"Choose from: {', '.join(CRITERIA)}."
        )
    if "competition" in criteria_list and not (competition_type or competitors_path):
        return (
            "The competition criterion needs competition_type (an OSM category) "
            "or competitors_path (your own layer)."
        )

    # Parse weights — strip parentheses and other non-numeric chars
    if weights:
        import re

        cleaned = re.sub(r"[^\d.,\s-]", "", weights)
        weight_vals = [float(w.strip()) for w in cleaned.split(",") if w.strip()]
        if len(weight_vals) != len(criteria_list):
            return f"Number of weights ({len(weight_vals)}) must match criteria ({len(criteria_list)})."
    else:
        weight_vals = [1.0] * len(criteria_list)

    raw_scores = {c: [] for c in criteria_list}
    population_sources = []

    competition_tags = None
    if "competition" in criteria_list and competition_type:
        competition_tags = tags_for_category(competition_type)

    competitor_frame = None
    if competitors_path:
        competitor_frame = read_layer_file(
            tool_input_path("competitors_path", competitors_path)
        )
        if competitor_frame.empty:
            return f"Competitor layer is empty: {competitors_path}"
        if competitor_frame.crs is None:
            competitor_frame = competitor_frame.set_crs("EPSG:4326")
        competitor_frame = competitor_frame.to_crs("EPSG:4326")

    if minutes:
        travel_areas = _travel_time_areas(site_list, travel_mode, minutes)
        if isinstance(travel_areas, str):
            return travel_areas
        population_areas = site_areas = travel_areas
        measured_inside = f"a {minutes} minute {travel_mode} area around each site"
    else:
        population_areas = [
            circle_around(site["lon"], site["lat"], POPULATION_RADIUS_M)
            for site in site_list
        ]
        site_areas = [
            circle_around(site["lon"], site["lat"], SITE_RADIUS_M)
            for site in site_list
        ]
        measured_inside = (
            "a straight-line distance, 2 km for population and 1 km for the rest"
        )

    site_elevations = [None] * len(site_list)
    if "flood_risk" in criteria_list:
        for start in range(0, len(site_list), OPENTOPODATA_MAX_LOCATIONS):
            batch = site_list[start : start + OPENTOPODATA_MAX_LOCATIONS]
            locations = "|".join(f"{s['lat']:.6f},{s['lon']:.6f}" for s in batch)
            elev_url = (
                f"https://api.opentopodata.org/v1/srtm90m?locations={locations}"
            )
            try:
                elev_resp = requests.get(elev_url, timeout=10)
                if elev_resp.status_code == 200:
                    elev_data = elev_resp.json()
                    if elev_data.get("status") == "OK":
                        for offset, result in enumerate(
                            elev_data.get("results", [])
                        ):
                            elev = result.get("elevation")
                            if elev is not None:
                                site_elevations[start + offset] = float(elev)
            except Exception:
                pass

    tag_groups = []
    if "amenities" in criteria_list:
        tag_groups.append(AMENITY_TAGS)
    if "transport" in criteria_list:
        tag_groups.append(TRANSPORT_TAGS)
    if "green_space" in criteria_list:
        tag_groups.append(GREEN_SPACE_TAGS)
    if competition_tags:
        tag_groups.append(competition_tags)

    all_osm_features = None
    osm_date = None
    overpass_failures = []
    if tag_groups:
        try:
            osm_tags = merge_tags(tag_groups)
            all_osm_features = osm_features_around(site_areas, osm_tags)
            osm_date = osm_date_around(site_areas, osm_tags)
        except Exception as error:
            overpass_failures.append(f"Overpass failed: {error}")

    for site_index, (site_area, population_area) in enumerate(
        zip(site_areas, population_areas)
    ):
        osm_features = None
        if all_osm_features is not None:
            osm_features = all_osm_features[all_osm_features.intersects(site_area)]

        for criterion in criteria_list:
            score = None
            if criterion == "population":
                score, population_source = population_inside(population_area)
                population_sources.append(population_source)

            elif criterion == "amenities" and osm_features is not None:
                score = len(features_matching_tags(osm_features, AMENITY_TAGS))

            elif criterion == "transport" and osm_features is not None:
                score = len(features_matching_tags(osm_features, TRANSPORT_TAGS))

            elif criterion == "flood_risk":
                score = site_elevations[site_index]

            elif criterion == "green_space" and osm_features is not None:
                greens = features_matching_tags(osm_features, GREEN_SPACE_TAGS)
                score = percent_covered(site_area, greens.geometry)

            elif criterion == "competition" and competitor_frame is not None:
                score = int(competitor_frame.intersects(site_area).sum())

            elif criterion == "competition" and osm_features is not None:
                score = len(features_matching_tags(osm_features, competition_tags))

            raw_scores[criterion].append(None if score is None else float(score))

    # a total is only comparable between sites measured on the same criteria
    weight_by_criterion = {}
    missing_notes = []
    for criterion, weight in zip(criteria_list, weight_vals):
        sites_without_data = [
            site["name"]
            for site, raw in zip(site_list, raw_scores[criterion])
            if raw is None
        ]
        if sites_without_data:
            missing_notes.append(
                f"{criterion} is left out of every total, there is no data for "
                f"{', '.join(sites_without_data)}."
            )
        else:
            weight_by_criterion[criterion] = weight
    missing_notes.extend(overpass_failures)

    total_weight = sum(weight_by_criterion.values())
    if not total_weight:
        return "\n".join(
            [
                "No site could be ranked: no weighted criterion has data for every site.",
                *missing_notes,
            ]
        )

    # Normalise scores to 0–100 per criterion
    norm_scores = {}
    for criterion in weight_by_criterion:
        vals = raw_scores[criterion]
        vmin = min(vals)
        vmax = max(vals)

        if vmax == vmin:
            norm_scores[criterion] = [50.0] * len(vals)
        elif criterion == "competition":
            # Fewer competitors = better (inverse)
            norm_scores[criterion] = [
                round((1 - (v - vmin) / (vmax - vmin)) * 100, 1) for v in vals
            ]
        else:
            # More = better, higher ground for flood_risk included
            norm_scores[criterion] = [
                round((v - vmin) / (vmax - vmin) * 100, 1) for v in vals
            ]

    # Compute weighted total
    totals = []
    for i in range(len(site_list)):
        weighted_sum = sum(
            norm_scores[c][i] * w for c, w in weight_by_criterion.items()
        )
        totals.append(round(weighted_sum / total_weight, 1))

    # Build result table
    rows = []
    for i, site in enumerate(site_list):
        row = {
            "name": site["name"],
            "lon": round(site["lon"], 4),
            "lat": round(site["lat"], 4),
            "total_score": totals[i],
            "rank": 0,  # filled after sorting
            "sites_left_out": resolved_sites.left_out_column(),
        }
        if "feature_id" in site:
            row["feature_id"] = site["feature_id"]
        if minutes:
            row["minutes"] = minutes
            row["mode"] = travel_mode
        if "population" in criteria_list:
            row["population_source"] = population_sources[i]
        if "competition" in criteria_list:
            if competition_type:
                row["competition_type"] = competition_type
            else:
                row["competitors_path"] = competitors_path
        if osm_date:
            row["osm_date"] = osm_date
        for criterion in criteria_list:
            raw = raw_scores[criterion][i]
            row[f"{criterion}_raw"] = float("nan") if raw is None else round(raw, 1)
            if criterion in weight_by_criterion:
                row[f"{criterion}_score"] = norm_scores[criterion][i]
                row[f"{criterion}_weight"] = weight_by_criterion[criterion]
        rows.append(row)

    # Rank by total score descending
    rows.sort(key=lambda r: r["total_score"], reverse=True)
    for rank, row in enumerate(rows, 1):
        row["rank"] = rank

    # Save as GPKG
    gdf = gpd.GeoDataFrame(
        rows,
        geometry=[Point(r["lon"], r["lat"]) for r in rows],
        crs="EPSG:4326",
    )

    if not output_filename:
        output_filename = "site_scores"

    # Strip .gpkg if already present to avoid double extension
    if output_filename.lower().endswith(".gpkg"):
        output_filename = output_filename[:-5]
    output_path = tool_output_path("output_filename", f"{output_filename}.gpkg")
    write_derived_layer(gdf, output_path, [resolved_sites.layer, competitor_frame])

    weights_used = ", ".join(
        f"{criterion} {weight:g}" for criterion, weight in weight_by_criterion.items()
    )
    parts = [
        f"Site scoring results. Weights: {weights_used}. Measured inside {measured_inside}.",
        "",
    ]
    for row in rows:
        figures = ", ".join(
            f"{criterion} {FIGURE_FORMATS.get(criterion, COUNT_FORMAT).format(row[f'{criterion}_raw'])}"
            f" (scores {row[f'{criterion}_score']:.0f})"
            for criterion in weight_by_criterion
        )
        parts.append(
            f"#{row['rank']} {row['name']}: {row['total_score']}/100, {figures}"
        )

    notes = [*resolved_sites.notes(), *missing_notes]
    if notes:
        parts.append("")
        parts.extend(notes)

    # Centre point
    mid_lon = np.mean([r["lon"] for r in rows])
    mid_lat = np.mean([r["lat"] for r in rows])

    parts.append("")
    parts.append(
        f"Saved to outputs/{output_filename}.gpkg. "
        f"Center: lon={mid_lon:.4f}, lat={mid_lat:.4f}"
    )
    parts.append(
        "In the answer, list every site in this order with its score and figures, then "
        "the weights and what they were measured inside. Recommend sites from the top "
        "of this ranking, and compare figures only as they are written here."
    )

    return "\n".join(parts)


TOOL_FUNCTION = score_sites
TOOL_SCHEMA = ScoreSitesArgs

"""
Ptolemy geodatabase tool.

Reads datasets, branches, and features from the platform's Ptolemy service
(versioned PostGIS geodatabase) and saves feature results as GPKG in outputs/
so downstream tools and emit_ui_spec can use them.
"""
from pydantic import BaseModel, Field
from typing import Optional
from src.core.layer_files import ATTRIBUTION_COLUMN, DATASET_COLUMN, replace_geopackage
from src.core.utils import tool_output_path


# ptolemy returns at most this many features per request, with no sign of the rest
PTOLEMY_PAGE_FEATURES = 10_000
EXPORT_MAXIMUM_FEATURES = 100_000
# ptolemy lowers a larger limit to 200
SEARCH_MAXIMUM_DATASETS = 200
MORE_FEATURES_NOTE = "The limit was reached and there are more features, so this is a part. "


class PtolemyQueryArgs(BaseModel):
    action: str = Field(
        ...,
        description=(
            "One of: 'search_datasets' (published data, by optional search and box), "
            "'list_datasets' (all datasets), "
            "'list_branches' (requires dataset_id), "
            "'export' (save a branch's features as GPKG, requires branch_id), "
            "'query_bbox' (features in a bounding box, requires branch_id and "
            "min_lon, min_lat, max_lon, max_lat)."
        ),
    )
    search: Optional[str] = Field(None, description="Words, all must match.")
    dataset_id: Optional[str] = Field(None, description="Dataset UUID.")
    branch_id: Optional[str] = Field(None, description="Branch UUID.")
    min_lon: Optional[float] = None
    min_lat: Optional[float] = None
    max_lon: Optional[float] = None
    max_lat: Optional[float] = None
    limit: Optional[int] = Field(
        None, ge=1, description="Most features to fetch, all if omitted."
    )
    output_filename: Optional[str] = Field(
        None, description="Output name, no extension."
    )


def _source_properties(api: str, branch_id: str, headers: dict) -> dict[str, str]:
    import requests

    branch = requests.get(f"{api}/branches/{branch_id}", headers=headers, timeout=15)
    branch.raise_for_status()
    dataset_id = branch.json()["dataset_id"]
    metadata = requests.get(
        f"{api}/datasets/{dataset_id}/metadata",
        headers=headers,
        timeout=15,
    )
    metadata.raise_for_status()
    attribution = metadata.json()["attribution"]
    credit = {ATTRIBUTION_COLUMN: attribution} if attribution else {}
    return {DATASET_COLUMN: dataset_id, **credit}


def ptolemy_query(
    action: str,
    dataset_id: str = None,
    branch_id: str = None,
    min_lon: float = None,
    min_lat: float = None,
    max_lon: float = None,
    max_lat: float = None,
    limit: int = None,
    output_filename: str = None,
    search: str = None,
) -> str:
    """
    Save features of the platform geodatabase, its shared versioned layers, as a
    file another tool reads, e.g. to buffer them.
    """
    import os

    base_url = os.environ.get("PTOLEMY_URL", "http://ptolemy:3000").rstrip("/")
    api = f"{base_url}/api/v1"

    from src.core.user_token import service_headers

    # the person who asked wins; PTOLEMY_API_TOKEN is the service account a
    # headless run falls back on
    headers = service_headers("PTOLEMY_API_TOKEN")

    import requests

    if action == "search_datasets":
        box = (min_lon, min_lat, max_lon, max_lat)
        if None in box and any(corner is not None for corner in box):
            return "ERROR: a box needs min_lon, min_lat, max_lon and max_lat."
        params = {
            "q": search or "",
            "limit": min(limit or SEARCH_MAXIMUM_DATASETS, SEARCH_MAXIMUM_DATASETS),
        }
        if None not in box:
            params["bbox"] = ",".join(str(corner) for corner in box)
        resp = requests.get(
            f"{api}/catalog/search", params=params, headers=headers, timeout=15
        )
        resp.raise_for_status()
        listings = resp.json()
        if not listings:
            return "No published dataset matches."
        lines = ["Published datasets:"]
        for listing in listings:
            edited = ", edited since" if listing["changed_since_version"] else ""
            west, south, east, north = listing["coverage"]
            lines.append(
                f"  • {listing['name']} (branch_id={listing['branch_id']}): "
                f"{listing['description']}. "
                f"{listing['feature_count']:,} {listing['geometry_type']} features, "
                f"version {listing['version']}{edited}, "
                f"licence {listing['license']} ({listing['license_url']}), "
                f"credit \"{listing['attribution']}\", "
                f"lon {west} to {east}, lat {south} to {north}"
            )
        if len(listings) == params["limit"]:
            lines.append("There may be more, so narrow the search or raise the limit.")
        lines.append("Use export or query_bbox with a branch_id to fetch features.")
        return "\n".join(lines)

    if action == "list_datasets":
        resp = requests.get(f"{api}/datasets", headers=headers, timeout=15)
        resp.raise_for_status()
        datasets = resp.json()
        if not datasets:
            return "No datasets in the Ptolemy geodatabase yet."
        lines = ["Ptolemy datasets:"]
        for d in datasets:
            lines.append(
                f"  • {d.get('name')} (id={d.get('id')}, "
                f"type={d.get('geometry_type')}, srid={d.get('srid')})"
            )
        lines.append("Use list_branches with a dataset_id to see its branches.")
        return "\n".join(lines)

    if action == "list_branches":
        if not dataset_id:
            return "ERROR: list_branches requires dataset_id."
        resp = requests.get(
            f"{api}/datasets/{dataset_id}/branches", headers=headers, timeout=15
        )
        resp.raise_for_status()
        branches = resp.json()
        if not branches:
            return f"Dataset {dataset_id} has no branches."
        lines = [f"Branches of dataset {dataset_id}:"]
        for b in branches:
            lines.append(f"  • {b.get('name')} (id={b.get('id')})")
        lines.append("Use export or query_bbox with a branch_id to fetch features.")
        return "\n".join(lines)

    if action == "export":
        if not branch_id:
            return "ERROR: export requires branch_id."
        import geopandas as gpd

        most = min(limit or EXPORT_MAXIMUM_FEATURES, EXPORT_MAXIMUM_FEATURES)
        features = []
        # one more than asked for shows whether the branch has more
        while len(features) <= most:
            page_size = min(PTOLEMY_PAGE_FEATURES, most + 1 - len(features))
            resp = requests.get(
                f"{api}/branches/{branch_id}/export/geojson",
                params={"limit": page_size, "offset": len(features)},
                headers=headers,
                timeout=60,
            )
            resp.raise_for_status()
            page = resp.json()["features"]
            features.extend(page)
            if len(page) < page_size:
                break
        if not features:
            return f"Branch {branch_id} has no features."
        has_more = len(features) > most
        if has_more and (limit is None or limit > EXPORT_MAXIMUM_FEATURES):
            return (
                f"ERROR: branch {branch_id} has more than the "
                f"{EXPORT_MAXIMUM_FEATURES:,} features one export can hold. "
                "Fetch part of it with query_bbox, or pass a smaller limit."
            )
        features = features[:most]
        source_properties = _source_properties(api, branch_id, headers)
        # from_features drops each feature's top-level id
        for feature in features:
            feature["properties"] = {
                **(feature.get("properties") or {}),
                "ptolemy_id": feature.get("id"),
                **source_properties,
            }
        gdf = gpd.GeoDataFrame.from_features(features, crs="EPSG:4326")
        name = output_filename or f"ptolemy_{branch_id[:8]}"
        if name.lower().endswith(".gpkg"):
            name = name[:-5]
        out_path = tool_output_path("output_filename", f"{name}.gpkg")
        replace_geopackage(gdf, out_path)
        bounds = gdf.total_bounds
        return (
            f"Exported {len(gdf)} features from Ptolemy branch {branch_id} "
            f"to outputs/{name}.gpkg. "
            f"{MORE_FEATURES_NOTE if has_more else ''}"
            f"Center: lon={(bounds[0] + bounds[2]) / 2:.4f}, "
            f"lat={(bounds[1] + bounds[3]) / 2:.4f}"
        )

    if action == "query_bbox":
        if not branch_id:
            return "ERROR: query_bbox requires branch_id."
        if None in (min_lon, min_lat, max_lon, max_lat):
            return "ERROR: query_bbox requires min_lon, min_lat, max_lon, max_lat."
        import geopandas as gpd
        from shapely import wkb as shapely_wkb

        resp = requests.get(
            f"{api}/branches/{branch_id}/features/bbox",
            params={
                "min_x": min_lon,
                "min_y": min_lat,
                "max_x": max_lon,
                "max_y": max_lat,
                # one more than asked for shows whether the box holds more
                "limit": min(
                    limit + 1 if limit else PTOLEMY_PAGE_FEATURES,
                    PTOLEMY_PAGE_FEATURES,
                ),
            },
            headers=headers,
            timeout=60,
        )
        resp.raise_for_status()
        feats = resp.json()
        if not feats:
            return "No features found in that bounding box."
        has_more = limit is not None and len(feats) > limit
        if len(feats) == PTOLEMY_PAGE_FEATURES and not has_more:
            return (
                f"ERROR: that bounding box holds {PTOLEMY_PAGE_FEATURES:,} or more "
                "features, the most one request returns. Ask for a smaller box or "
                "a smaller limit."
            )
        feats = feats[:limit]
        source_properties = _source_properties(api, branch_id, headers)
        records = []
        for f in feats:
            props = dict(f.get("properties") or {})
            props["ptolemy_id"] = f.get("id")
            props.update(source_properties)
            props["geometry"] = shapely_wkb.loads(bytes(f["geometry_wkb"]))
            records.append(props)
        gdf = gpd.GeoDataFrame(records, geometry="geometry", crs="EPSG:4326")
        name = output_filename or f"ptolemy_bbox_{branch_id[:8]}"
        if name.lower().endswith(".gpkg"):
            name = name[:-5]
        out_path = tool_output_path("output_filename", f"{name}.gpkg")
        replace_geopackage(gdf, out_path)
        return (
            f"Fetched {len(gdf)} features from Ptolemy branch {branch_id} "
            f"in bbox ({min_lon},{min_lat},{max_lon},{max_lat}), "
            f"saved to outputs/{name}.gpkg. "
            f"{MORE_FEATURES_NOTE if has_more else ''}"
        )

    return (
        f"ERROR: Unknown action '{action}'. "
        "Use search_datasets, list_datasets, list_branches, export, or query_bbox."
    )


TOOL_FUNCTION = ptolemy_query
TOOL_SCHEMA = PtolemyQueryArgs

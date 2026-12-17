from pydantic import BaseModel, Field
from typing import Optional
from src.core.geodesic import circle_around
from src.core.layer_files import open_raster_file
from src.core.layer_files import read_layer_file
from src.core.place_lookup import geocode_point, place_not_found
from src.core.utils import (
    population_raster_path,
    tool_input_path,
    tool_input_path_or_none,
    tool_output_path,
)

from ._osm_features import osm_features_inside

DEFAULT_STUDY_RADIUS_M = 10_000


class ServiceGapArgs(BaseModel):
    place_name: str = Field(
        ...,
        description=(
            "Place to analyse, e.g. 'Leeds city centre'. The study area unless "
            "boundary_path is given."
        ),
    )
    service_path: str = Field(
        ...,
        description=(
            "Service facility layer (points or polygons), a filename in outputs/ or "
            "user_data/, not a path. Also accepts an OSM keyword like 'hospitals' or "
            "'schools' to download it instead."
        ),
    )
    service_radius_km: float = Field(
        1.0,
        description="Catchment radius in km: a cell is served within this distance of a facility.",
    )
    boundary_path: Optional[str] = Field(
        None,
        description=(
            "Boundary polygon (GPKG) to clip to, a filename in outputs/, not a path. "
            "Defaults to a 10 km circle around place_name."
        ),
    )
    grid_resolution_m: int = Field(
        500,
        description="Grid cell size in metres, 250 to 1000. Smaller is finer and slower.",
    )
    population_weight: bool = Field(
        False,
        description=(
            "Weight gap cells by population from ghsl_pop.tif in user_data/ or the "
            "project root. Needs that file."
        ),
    )
    output_filename: Optional[str] = Field(
        None,
        description="Output name, no extension.",
    )


def population_per_cell(raster_path, grid_transform, grid_shape, metric_crs):
    import numpy as np
    import rasterio
    from rasterio.warp import Resampling, reproject

    populations = np.full(grid_shape, np.nan)
    with open_raster_file(raster_path) as raster:
        reproject(
            rasterio.band(raster, 1),
            populations,
            src_nodata=raster.nodata,
            dst_transform=grid_transform,
            dst_crs=metric_crs,
            dst_nodata=np.nan,
            # splits a raster cell between the grid cells it overlaps
            resampling=Resampling.sum,
        )
    return populations


def service_gap(
    place_name: str,
    service_path: str,
    service_radius_km: float = 1.0,
    boundary_path: str = None,
    grid_resolution_m: int = 500,
    population_weight: bool = False,
    output_filename: str = None,
) -> str:
    """
    Find areas under-served by a facility type (hospitals, schools, parks).

    Grids the study area and classifies each cell: SERVED within
    service_radius_km of a facility, UNDERSERVED 1 to 3x the radius, GAP
    beyond 3x. Returns a polygon GPKG, one row per cell.
    Call emit_ui_spec after with ui_type='map'.
    """
    import traceback

    try:
        import geopandas as gpd
        import numpy as np
        import re
        import shapely
        from shapely.geometry import box

        population_raster = population_raster_path() if population_weight else None
        if population_weight and not population_raster:
            return (
                "population_weight needs a GHS-POP raster and there is none. Upload one "
                "as ghsl_pop.tif, or leave population_weight out."
            )

        # ── Study area ──────────────────────────────────────────────────────────
        if boundary_path:
            bnd_full = tool_input_path("boundary_path", boundary_path)
            bnd_gdf = read_layer_file(bnd_full).to_crs("EPSG:4326")
            study_poly = bnd_gdf.union_all()
            centroid = study_poly.centroid
            lat, lon = centroid.y, centroid.x
        else:
            # Geocode place to get a bounding area
            _coord_m = re.match(
                r"^\s*(-?\d+\.?\d*)[,\s]+(-?\d+\.?\d*)\s*$", place_name.strip()
            )
            if _coord_m:
                lat, lon = float(_coord_m.group(1)), float(_coord_m.group(2))
            else:
                location = geocode_point(place_name)
                if location is None:
                    return place_not_found(place_name)
                lat, lon = location
            study_poly = circle_around(lon, lat, DEFAULT_STUDY_RADIUS_M)

        # ── Project to metric CRS ───────────────────────────────────────────────
        utm_zone = int((lon + 180) / 6) + 1
        utm_epsg = 32600 + utm_zone if lat >= 0 else 32700 + utm_zone
        metric_crs = f"EPSG:{utm_epsg}"

        study_gdf = gpd.GeoDataFrame(geometry=[study_poly], crs="EPSG:4326").to_crs(
            metric_crs
        )
        study_bounds = study_gdf.total_bounds  # minx, miny, maxx, maxy
        minx, miny, maxx, maxy = study_bounds

        # ── Build grid ──────────────────────────────────────────────────────────
        res = max(100, int(grid_resolution_m))
        xs = np.arange(minx + res / 2, maxx, res)
        ys = np.arange(miny + res / 2, maxy, res)

        if len(xs) * len(ys) > 50000:
            # Auto-coarsen if grid would be too large
            res = int(np.sqrt((maxx - minx) * (maxy - miny) / 50000))
            xs = np.arange(minx + res / 2, maxx, res)
            ys = np.arange(miny + res / 2, maxy, res)

        radius_m = service_radius_km * 1000
        served_thresh = radius_m
        underserved_thresh = radius_m * 3

        # ── Service facilities ──────────────────────────────────────────────────
        OSM_SERVICE_TAGS = {
            "hospitals": {"amenity": "hospital"},
            "hospital": {"amenity": "hospital"},
            "schools": {"amenity": ["school", "college"]},
            "school": {"amenity": ["school", "college"]},
            "pharmacies": {"amenity": "pharmacy"},
            "pharmacy": {"amenity": "pharmacy"},
            "gp": {"amenity": "doctors"},
            "doctors": {"amenity": "doctors"},
            "parks": {"leisure": "park"},
            "park": {"leisure": "park"},
            "supermarkets": {"shop": "supermarket"},
            "supermarket": {"shop": "supermarket"},
            "libraries": {"amenity": "library"},
            "library": {"amenity": "library"},
            "fire_stations": {"amenity": "fire_station"},
            "police": {"amenity": "police"},
            "bus_stops": {"highway": "bus_stop"},
            "transit": {"public_transport": True},
            "nurseries": {"amenity": "kindergarten"},
            "clinics": {"amenity": ["clinic", "doctors", "dentist"]},
        }

        searched_area = None
        svc_full = tool_input_path_or_none("service_path", service_path)
        if svc_full:
            gdf_svc = read_layer_file(svc_full)
        else:
            # Try OSM download
            key = service_path.lower().strip()
            tags = OSM_SERVICE_TAGS.get(key)
            if not tags:
                # Try key=value format
                if "=" in key:
                    k, v = key.split("=", 1)
                    tags = {k.strip(): v.strip()}
                else:
                    return (
                        f"Service file '{service_path}' not found and not a recognised OSM type. "
                        f"Known types: {', '.join(OSM_SERVICE_TAGS.keys())}. "
                        f"Or use key=value syntax like 'amenity=hospital'."
                    )
            # a cell centre can be up to one cell outside the study area
            searched_area = study_gdf.geometry.iloc[0].buffer(underserved_thresh + res)
            try:
                gdf_svc = osm_features_inside(
                    gpd.GeoSeries([searched_area], crs=metric_crs)
                    .to_crs("EPSG:4326")
                    .iloc[0],
                    tags,
                )
            except Exception as e:
                return f"Could not download OSM data for '{service_path}': {e}"
            if gdf_svc.empty:
                return (
                    f"No '{service_path}' features found in the study area or within "
                    f"{underserved_thresh / 1000:g}km of it, so all of it is a gap."
                )

        if gdf_svc.empty:
            return f"Service layer is empty: {service_path}"

        if gdf_svc.crs is None:
            gdf_svc = gdf_svc.set_crs("EPSG:4326")
        gdf_svc = gdf_svc.to_crs("EPSG:4326")

        # Use centroids for polygon services
        gdf_svc_m = gdf_svc.to_crs(metric_crs)
        if not gdf_svc_m.geometry.geom_type.str.contains("Point").all():
            gdf_svc_m = gdf_svc_m.copy()
            gdf_svc_m["geometry"] = gdf_svc_m.geometry.centroid

        svc_pts = np.array(
            [
                (geom.x, geom.y)
                for geom in gdf_svc_m.geometry
                if geom and not geom.is_empty
            ]
        )
        if len(svc_pts) == 0:
            return "Service layer has no valid geometries."

        # Build vectorised distance calculation using broadcasting
        # For each grid cell centre, compute minimum distance to any facility
        gx, gy = np.meshgrid(xs, ys)
        gx_flat = gx.ravel()
        gy_flat = gy.ravel()

        # Distance in batches to avoid memory issues
        batch = 5000
        min_dists = np.zeros(len(gx_flat))
        for i in range(0, len(gx_flat), batch):
            gxb = gx_flat[i : i + batch]
            gyb = gy_flat[i : i + batch]
            # Shape: (n_cells, n_facilities)
            dx = gxb[:, None] - svc_pts[:, 0][None, :]
            dy = gyb[:, None] - svc_pts[:, 1][None, :]
            dists = np.sqrt(dx**2 + dy**2)
            min_dists[i : i + batch] = dists.min(axis=1)

        nearest_is_known = np.ones(len(gx_flat), dtype=bool)
        if searched_area is not None:
            # a facility past the searched edge can be nearer than the one found
            nearest_is_known = min_dists <= shapely.distance(
                shapely.points(gx_flat, gy_flat), searched_area.boundary
            )

        # ── Optional population weighting ───────────────────────────────────────
        pop_vals = None
        if population_raster:
            from rasterio import Affine

            pop_vals = population_per_cell(
                population_raster,
                Affine(res, 0, minx, 0, res, miny),
                gx.shape,
                metric_crs,
            ).ravel()
            if np.isnan(pop_vals).all():
                return "The population raster does not cover the study area."

        # ── Build grid cell polygons ─────────────────────────────────────────────
        study_union_m = study_gdf.union_all()
        half = res / 2

        rows_data = []
        for idx in range(len(gx_flat)):
            cx, cy = gx_flat[idx], gy_flat[idx]
            cell = box(cx - half, cy - half, cx + half, cy + half)
            # Clip to study area
            if not study_union_m.intersects(cell):
                continue
            cell_clipped = study_union_m.intersection(cell)
            if cell_clipped.is_empty:
                continue

            d = float(min_dists[idx])
            if d <= served_thresh:
                gap_class = "SERVED"
                gap_score = 0
            elif d <= underserved_thresh:
                gap_class = "UNDERSERVED"
                gap_score = 1
            else:
                gap_class = "GAP"
                gap_score = 2

            row = {
                "geometry": cell_clipped,
                "min_dist_m": round(d, 0) if nearest_is_known[idx] else float("nan"),
                "gap_class": gap_class,
                "gap_score": gap_score,
            }
            if pop_vals is not None:
                share_in_study_area = cell_clipped.area / cell.area
                row["population"] = float(pop_vals[idx]) * share_in_study_area
            rows_data.append(row)

        if not rows_data:
            return "No grid cells intersected with the study area."

        out_gdf = gpd.GeoDataFrame(rows_data, crs=metric_crs).to_crs("EPSG:4326")

        # ── Output filename ─────────────────────────────────────────────────────
        if not output_filename:
            safe = re.sub(r"[^\w]", "_", place_name.lower())[:16].strip("_")
            svc_name = re.sub(r"[^\w]", "_", str(service_path).lower())[:12].strip("_")
            output_filename = f"{safe}_gap_{svc_name}"
        if output_filename.lower().endswith(".gpkg"):
            output_filename = output_filename[:-5]

        output_path = tool_output_path(
            "output_filename", f"{output_filename}.gpkg"
        )
        out_gdf.to_file(output_path, driver="GPKG")

        # ── Summary ─────────────────────────────────────────────────────────────
        total_cells = len(out_gdf)
        n_served = int((out_gdf["gap_score"] == 0).sum())
        n_under = int((out_gdf["gap_score"] == 1).sum())
        n_gap = int((out_gdf["gap_score"] == 2).sum())
        pct_gap = round(n_gap / total_cells * 100, 1) if total_cells else 0
        pct_under = round(n_under / total_cells * 100, 1) if total_cells else 0

        pop_note = ""
        if pop_vals is not None:
            pop_gap = int(out_gdf[out_gdf["gap_score"] == 2]["population"].sum())
            pop_under = int(out_gdf[out_gdf["gap_score"] == 1]["population"].sum())
            pop_note = f" Estimated population in gaps: {pop_gap:,}, underserved: {pop_under:,}."
            uncovered = int(out_gdf["population"].isna().sum())
            if uncovered:
                pop_note += (
                    f" {uncovered} cells are outside the population raster and are "
                    "not counted."
                )

        return (
            f"Service gap analysis for '{place_name}' — {service_path} within {service_radius_km}km. "
            f"{len(svc_pts)} facilities found. "
            f"Grid: {total_cells} cells at {res}m resolution. "
            f"Served: {n_served} ({round(n_served/total_cells*100,1) if total_cells else 0}%), "
            f"Underserved: {n_under} ({pct_under}%), "
            f"Gap: {n_gap} ({pct_gap}%).{pop_note} "
            f"Saved to outputs/{output_filename}.gpkg. "
            f"Each cell carries 'gap_score' and 'gap_class' (0=served, 1=underserved, 2=gap). "
            f"Shade it by passing 'gap_score' as the fourth part of the emit_ui_spec layer "
            f"entry: 'Service gaps|outputs/{output_filename}.gpkg|#ff6b35|gap_score'."
        )

    except Exception as e:
        return f"service_gap failed: {str(e)}\n{traceback.format_exc()}"


TOOL_FUNCTION = service_gap
TOOL_SCHEMA = ServiceGapArgs

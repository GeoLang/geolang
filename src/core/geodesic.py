from __future__ import annotations

from pyproj import Geod
from shapely.geometry import Point
from shapely.geometry.base import BaseGeometry
from shapely.ops import orient

AZIMUTHAL_EQUIDISTANT = "+proj=aeqd +lat_0={lat} +lon_0={lon} +datum=WGS84 +units=m"
WGS84_ELLIPSOID = Geod(ellps="WGS84")


def metric_crs_centred_on(center_lon: float, center_lat: float) -> str:
    # in web mercator a distance is too long by 1/cos(latitude)
    return AZIMUTHAL_EQUIDISTANT.format(lat=center_lat, lon=center_lon)


def circle_around(center_lon: float, center_lat: float, radius_metres: float) -> BaseGeometry:
    import geopandas as gpd

    circle = gpd.GeoSeries(
        [Point(0, 0).buffer(radius_metres)],
        crs=metric_crs_centred_on(center_lon, center_lat),
    )
    return circle.to_crs("EPSG:4326").iloc[0]


def geodesic_area_km2(geometry: BaseGeometry) -> float:
    if geometry.is_empty:
        return 0.0
    if geometry.geom_type == "Polygon":
        # geod returns a negative area for a clockwise ring
        square_metres, _ = WGS84_ELLIPSOID.geometry_area_perimeter(orient(geometry))
        return square_metres / 1e6
    return sum((geodesic_area_km2(part) for part in getattr(geometry, "geoms", ())), 0.0)


def geodesic_length_km(geometry: BaseGeometry) -> float:
    if geometry.geom_type == "LineString":
        return WGS84_ELLIPSOID.geometry_length(geometry) / 1000
    return sum((geodesic_length_km(part) for part in getattr(geometry, "geoms", ())), 0.0)


def percent_covered(area: BaseGeometry, geometries) -> float:
    parts = geometries.explode(index_parts=False)
    polygons = parts[parts.geom_type.isin(["Polygon", "MultiPolygon"])]
    covered = polygons.union_all().intersection(area)
    return 100 * geodesic_area_km2(covered) / geodesic_area_km2(area)

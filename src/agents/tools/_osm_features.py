from itertools import pairwise

from src.core.osm_extract import (
    OSM_DATE_COLUMN,
    extract_coverage,
    features_in_extract,
)

NO_MATCH_MESSAGE = "No matching features"

# areas further apart than this get a query each
LONGEST_CORRIDOR_DEGREES = 0.5
CORRIDOR_WIDTH_DEGREES = 0.0001


def osm_features_inside(polygon, tags: dict):
    local_features = features_in_extract(polygon, tags)
    if local_features is not None:
        return local_features

    import geopandas as gpd
    import osmnx as ox

    try:
        features = ox.features_from_polygon(polygon, tags=tags)
    except ValueError as error:
        # osmnx raises the same class for no match and for an unreadable response
        if NO_MATCH_MESSAGE not in str(error):
            raise
        return gpd.GeoDataFrame(geometry=[], crs="EPSG:4326")
    # osmnx returns one feature several times when it splits a large area
    return features[~features.index.duplicated()]


def osm_features_around(areas: list, tags: dict):
    import pandas as pd

    features = pd.concat(
        [osm_features_inside(polygon, tags) for polygon in _joined_boxes(areas)]
    )
    return features[~features.index.duplicated()]


def osm_date_around(areas: list, tags: dict) -> str | None:
    coverages = [extract_coverage(polygon, tags) for polygon in _joined_boxes(areas)]
    if any(coverage is None for coverage in coverages):
        return None
    # the column is empty when the header of the osm file has no date
    date = coverages[0].get(OSM_DATE_COLUMN)
    return date if isinstance(date, str) else None


def _joined_boxes(areas: list) -> list:
    from shapely import union_all
    from shapely.geometry import LineString, box

    groups = []
    for area in sorted(areas, key=lambda area: area.centroid.x):
        neighbour = groups[-1][-1] if groups else None
        if (
            neighbour is not None
            and neighbour.centroid.distance(area.centroid) < LONGEST_CORRIDOR_DEGREES
        ):
            groups[-1].append(area)
        else:
            groups.append([area])
    # osmnx queries the convex hull of a multipolygon, so corridors join the boxes into one polygon
    return [
        union_all(
            [box(*area.bounds) for area in group]
            + [
                LineString([first.centroid, second.centroid]).buffer(
                    CORRIDOR_WIDTH_DEGREES
                )
                for first, second in pairwise(group)
            ]
        )
        for group in groups
    ]

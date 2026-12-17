NO_MATCH_MESSAGE = "No matching features"


def osm_features_inside(polygon, tags: dict):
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

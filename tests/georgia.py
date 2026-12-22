from pathlib import Path

import geopandas as gpd
import pandas as pd


def georgia_counties() -> gpd.GeoDataFrame:
    table = pd.read_csv(Path(__file__).parent / "fixtures" / "georgia.csv")
    table["name"] = table["AreaKey"].map("county {}".format)
    return gpd.GeoDataFrame(
        table,
        geometry=gpd.points_from_xy(table["Longitud"], table["Latitude"]),
        crs="EPSG:4326",
    )

import json
import re
from collections import defaultdict
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from src.core.layer_files import read_layer_file
from src.core.place_lookup import GeocoderUnavailable, geocode_batch
from src.core.utils import tool_input_path

if TYPE_CHECKING:
    from geopandas import GeoDataFrame

COORDINATE_PAIR = re.compile(r"^\s*(-?\d+\.?\d*)[,\s]+(-?\d+\.?\d*)\s*$")

# compared without case
SITE_NAME_COLUMNS = ("name", "site", "site name", "site_name", "label", "address")

PTOLEMY_ID_COLUMN = "ptolemy_id"

# about a metre
SAME_PLACE_DECIMALS = 5


@dataclass
class ResolvedSites:
    sites: list[dict]
    names_without_position: list[str] = field(default_factory=list)
    layer: "GeoDataFrame | None" = None

    def left_out_column(self) -> str:
        return json.dumps(self.names_without_position)

    def notes(self) -> list[str]:
        notes = []
        if self.names_without_position:
            notes.append(
                "Left out, the file has no coordinates for them: "
                f"{', '.join(self.names_without_position)}."
            )
        names_by_place = defaultdict(list)
        for site in self.sites:
            place = (
                round(site["lat"], SAME_PLACE_DECIMALS),
                round(site["lon"], SAME_PLACE_DECIMALS),
            )
            names_by_place[place].append(site["name"])
        for names in names_by_place.values():
            if len(names) > 1:
                notes.append(f"Listed more than once at one place: {', '.join(names)}.")
        return notes


def resolve_sites(
    sites: str | None, sites_path: str | None, name_column: str | None = None
) -> ResolvedSites | str:
    if bool(sites) == bool(sites_path):
        return (
            "Give either sites (semicolon-separated names or 'lat, lon' pairs) or "
            "sites_path (a layer filename), not both and not neither."
        )
    if sites_path:
        return _sites_from_layer(sites_path, name_column)
    return _sites_from_names(sites)


def _sites_from_names(sites: str) -> ResolvedSites | str:
    names = [part.strip() for part in sites.split(";") if part.strip()]
    coordinates = {name: COORDINATE_PAIR.match(name) for name in names}
    place_names = [name for name in names if not coordinates[name]]
    try:
        answers = dict(zip(place_names, geocode_batch(place_names), strict=True))
    except GeocoderUnavailable as error:
        return f"Could not geocode the sites: {error}"

    resolved = []
    for name in names:
        pair = coordinates[name]
        if pair:
            resolved.append(
                {"name": name, "lat": float(pair.group(1)), "lon": float(pair.group(2))}
            )
            continue
        hits = answers[name]
        if not hits:
            return f"Could not geocode '{name}': the platform geocoder found no match."
        resolved.append({"name": name, "lat": hits[0]["lat"], "lon": hits[0]["lon"]})
    return ResolvedSites(resolved)


def _sites_from_layer(sites_path: str, name_column: str | None) -> ResolvedSites | str:

    frame = read_layer_file(tool_input_path("sites_path", sites_path))
    if frame.empty:
        return f"Sites layer is empty: {sites_path}"
    if frame.crs is None:
        frame = frame.set_crs("EPSG:4326")
    elif frame.crs.to_epsg() != 4326:
        frame = frame.to_crs("EPSG:4326")

    columns = [column for column in frame.columns if column != "geometry"]
    if name_column and name_column not in frame.columns:
        return (
            f"sites_path has no column '{name_column}'. "
            f"It carries: {', '.join(columns) or 'no attribute columns'}."
        )
    column_by_lowercase = {column.lower(): column for column in reversed(columns)}
    chosen = name_column or next(
        (
            column_by_lowercase[name]
            for name in SITE_NAME_COLUMNS
            if name in column_by_lowercase
        ),
        None,
    )

    resolved = []
    names_without_position = []
    for position, (_, row) in enumerate(frame.iterrows(), start=1):
        geometry = row.geometry
        name = str(row[chosen]) if chosen else f"site {position}"
        if geometry is None or geometry.is_empty:
            names_without_position.append(name)
            continue
        point = geometry if geometry.geom_type == "Point" else geometry.centroid
        site = {"name": name, "lat": float(point.y), "lon": float(point.x)}
        if PTOLEMY_ID_COLUMN in frame.columns:
            site["feature_id"] = str(row[PTOLEMY_ID_COLUMN])
        resolved.append(site)
    if not resolved:
        return f"No site has a geometry in {sites_path}."
    return ResolvedSites(resolved, names_without_position, layer=frame)

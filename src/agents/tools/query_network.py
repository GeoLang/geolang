import re
from typing import Literal, Optional

from pydantic import BaseModel, Field

from src.core.geodesic import WGS84_ELLIPSOID, geodesic_length_km
from src.core.layer_files import SOURCE_COLUMNS, replace_geopackage, unused_column_names
from src.core.place_lookup import geocode_point, place_not_found
from src.core.utils import tool_output_path

from ._ptolemy import branch_features, dataset_source_properties, ptolemy_json

MAIN_BRANCH = "main"
NETWORK_MAXIMUM_LINES = 50_000
ROAD_NAMES_SHOWN = 20
PARTS_SHOWN = 8
LATITUDE_LONGITUDE = re.compile(r"\s*(-?\d+\.?\d*)[,\s]+(-?\d+\.?\d*)\s*")
# GDAL writes these two itself
GEOPACKAGE_COLUMNS = ("fid", "geometry")


class QueryNetworkArgs(BaseModel):
    action: Literal["trace", "path", "reach", "parts", "position", "section"] = Field(
        ...,
        description=(
            "trace: lines downstream or upstream of start. path: shortest from start to "
            "end. reach: lines within distance_km of start. parts: groups not joined. "
            "position: km of start on a road. section: from_km to to_km of a road."
        ),
    )
    dataset_id: str
    start: Optional[str] = Field(None, description="Place name or 'lat,lon'.")
    end: Optional[str] = None
    direction: Literal["downstream", "upstream", "both"] = "downstream"
    distance_km: Optional[float] = None
    road: Optional[str] = None
    from_km: Optional[float] = None
    to_km: Optional[float] = None
    output_filename: Optional[str] = None


class Refused(Exception):
    pass


def _point(place: str | None, argument: str) -> tuple[float, float]:
    if not place:
        raise Refused(f"ERROR: this action needs {argument}.")
    coordinates = LATITUDE_LONGITUDE.fullmatch(place)
    if coordinates:
        return float(coordinates[1]), float(coordinates[2])
    point = geocode_point(place)
    if point is None:
        raise Refused(place_not_found(place))
    return point


def _load_network(dataset_id: str):
    import networkx as nx
    from shapely.geometry import shape

    networks = ptolemy_json(f"/datasets/{dataset_id}/networks")
    if len(networks) != 1:
        raise Refused(
            f"ERROR: dataset {dataset_id} has {len(networks)} networks, and this needs "
            "one. The Networks panel of the viewer makes one from a line layer."
        )
    network_id = networks[0]["id"]
    branches = ptolemy_json(f"/datasets/{dataset_id}/branches")
    [branch_id] = [branch["id"] for branch in branches if branch["name"] == MAIN_BRANCH]
    features = branch_features(branch_id, NETWORK_MAXIMUM_LINES)
    if len(features) > NETWORK_MAXIMUM_LINES:
        raise Refused(f"ERROR: the network has over {NETWORK_MAXIMUM_LINES:,} lines.")
    lines = {feature["id"]: feature for feature in features}

    network = nx.MultiDiGraph()
    for junction in ptolemy_json(f"/networks/{network_id}/junctions", timeout=60):
        network.add_node(junction["id"], position=junction["geometry"]["coordinates"])
    for edge in ptolemy_json(f"/networks/{network_id}/edges", timeout=60):
        ends = edge["from_junction"], edge["to_junction"]
        feature = lines.get(edge["feature_id"])
        if feature is None or not edge["enabled"] or None in ends:
            continue
        line = shape(feature["geometry"])
        start, end = (network.nodes[junction]["position"] for junction in ends)
        if _metres_between(line.coords[0], start) > _metres_between(line.coords[0], end):
            line = line.reverse()
        network.add_edge(
            *ends,
            key=edge["id"],
            line=line,
            length_m=geodesic_length_km(line) * 1000,
            properties=feature["properties"],
        )
    if not network.edges:
        raise Refused(f"ERROR: the network of dataset {dataset_id} has no lines.")
    return network


def _metres_between(one, other) -> float:
    return WGS84_ELLIPSOID.inv(one[0], one[1], other[0], other[1])[2]


def _nearest_junction(network, point: tuple[float, float]) -> tuple[str, float]:
    latitude, longitude = point
    metres = {
        junction: _metres_between(position, (longitude, latitude))
        for junction, position in network.nodes(data="position")
    }
    nearest = min(metres, key=metres.get)
    return nearest, metres[nearest]


def _part_of_line(line, from_metres: float, to_metres: float):
    import numpy as np
    from shapely.ops import substring

    longitudes, latitudes = line.xy
    metres = np.concatenate([[0], np.cumsum(WGS84_ELLIPSOID.line_lengths(longitudes, latitudes))])
    degrees = np.concatenate([[0], np.cumsum(np.hypot(np.diff(longitudes), np.diff(latitudes)))])
    return substring(line, *np.interp([from_metres, to_metres], metres, degrees))


def _row(properties: dict, line, **results) -> dict:
    names = unused_column_names(properties, [*results, *GEOPACKAGE_COLUMNS, *SOURCE_COLUMNS])
    return {**dict(zip(names, properties.values())), **results, "geometry": line}


def _edge_rows(edges) -> list[dict]:
    return [
        _row(edge["properties"], edge["line"], length_m=round(edge["length_m"], 1))
        for edge in edges
    ]


def _save(rows: list[dict], dataset_id: str, action: str, output_filename: str | None) -> str:
    import geopandas as gpd

    name = (output_filename or f"network_{action}_{dataset_id[:8]}").removesuffix(".gpkg")
    layer = gpd.GeoDataFrame(rows, geometry="geometry", crs="EPSG:4326").assign(
        **dataset_source_properties(dataset_id)
    )
    replace_geopackage(layer, tool_output_path("output_filename", f"{name}.gpkg"))
    west, south, east, north = layer.total_bounds
    return (
        f"Saved to outputs/{name}.gpkg. "
        f"Center: lon={(west + east) / 2:.4f}, lat={(south + north) / 2:.4f}"
    )


def _total_km(rows: list[dict]) -> float:
    return sum(row["length_m"] for row in rows) / 1000


def _trace(network, point, direction: str) -> tuple[list[dict], str]:
    import networkx as nx

    views = {
        "downstream": network,
        "upstream": network.reverse(copy=False),
        "both": network.to_undirected(as_view=True),
    }
    start, snap_metres = _nearest_junction(network, point)
    reached = nx.single_source_dijkstra_path_length(views[direction], start, weight="length_m")
    rows = _edge_rows(
        edge
        for tail, head, edge in network.edges(data=True)
        if (direction != "upstream" and tail in reached)
        or (direction != "downstream" and head in reached)
    )
    if not rows:
        raise Refused(f"No line is {direction} of the junction nearest to start.")
    way = "both ways" if direction == "both" else direction
    return rows, (
        f"{len(rows)} lines, {_total_km(rows):.3f} km, are reached {way}. The farthest "
        f"junction is {max(reached.values()) / 1000:.3f} km away. The start is the "
        f"junction {snap_metres:.1f} m from the point."
    )


def _path(network, start_point, end_point) -> tuple[list[dict], str]:
    import networkx as nx

    start, start_metres = _nearest_junction(network, start_point)
    end, end_metres = _nearest_junction(network, end_point)
    joined = network.to_undirected(as_view=True)
    try:
        junctions = nx.dijkstra_path(joined, start, end, weight="length_m")
    except nx.NetworkXNoPath as error:
        raise Refused("The two points are on parts of the network that are not joined.") from error
    rows = _edge_rows(
        min(joined.get_edge_data(tail, head).values(), key=lambda edge: edge["length_m"])
        for tail, head in zip(junctions, junctions[1:])
    )
    if not rows:
        raise Refused("ERROR: start and end are nearest to the same junction.")
    return rows, (
        f"The shortest path has {len(rows)} lines and is {_total_km(rows):.3f} km long. "
        f"The start is {start_metres:.1f} m and the end {end_metres:.1f} m from the "
        "nearest junction."
    )


def _reach(network, point, distance_km: float | None) -> tuple[list[dict], str]:
    import networkx as nx

    if distance_km is None or distance_km <= 0:
        raise Refused("ERROR: reach needs a distance_km above 0.")
    limit = distance_km * 1000
    start, snap_metres = _nearest_junction(network, point)
    reached = nx.single_source_dijkstra_path_length(
        network.to_undirected(as_view=True), start, cutoff=limit, weight="length_m"
    )
    rows = []
    for tail, head, edge in network.edges(data=True):
        length = edge["length_m"]
        from_tail = limit - reached.get(tail, limit)
        from_head = limit - reached.get(head, limit)
        pieces = (
            [(0, length)]
            if from_tail + from_head >= length
            else [(0, from_tail), (length - from_head, length)]
        )
        rows += [
            _row(
                edge["properties"],
                _part_of_line(edge["line"], begin, stop),
                length_m=round(stop - begin, 1),
            )
            for begin, stop in pieces
            if stop > begin
        ]
    if not rows:
        raise Refused("ERROR: no line starts at the junction nearest to start.")
    return rows, (
        f"{_total_km(rows):.3f} km of lines are within {distance_km} km along the network. "
        f"The start is the junction {snap_metres:.1f} m from the point."
    )


def _parts(network) -> tuple[list[dict], str]:
    import networkx as nx

    groups = [
        _edge_rows(edge for _, _, edge in network.subgraph(junctions).edges(data=True))
        for junctions in nx.weakly_connected_components(network)
    ]
    longest_first = sorted(filter(None, groups), key=_total_km, reverse=True)
    rows = [
        {**row, "part": f"part {number}"}
        for number, group in enumerate(longest_first, start=1)
        for row in group
    ]
    listed = "; ".join(
        f"part {number}: {len(group)} lines, {_total_km(group):.3f} km"
        for number, group in enumerate(longest_first[:PARTS_SHOWN], start=1)
    )
    return rows, (
        f"The network has {len(longest_first)} parts that are not joined to each other. "
        f"{listed}. Colour the layer by 'part'."
    )


def _find_road(dataset_id: str, name: str | None) -> dict:
    roads = ptolemy_json(f"/datasets/{dataset_id}/routes", timeout=60)
    if not roads:
        raise Refused(
            f"ERROR: dataset {dataset_id} has no roads with km. The Networks panel of the "
            "viewer makes them from a line layer."
        )
    matches = [road for road in roads if name is None or road["name"].lower() == name.lower()]
    if len(matches) == 1:
        return matches[0]
    names = ", ".join(road["name"] for road in roads[:ROAD_NAMES_SHOWN])
    raise Refused(f"ERROR: pass road as one of the {len(roads)} roads: {names}")


def _position(road: dict, point) -> tuple[list[dict], str]:
    from shapely.geometry import shape

    latitude, longitude = point
    measure = ptolemy_json(f"/routes/{road['id']}/locate", {"lng": longitude, "lat": latitude})[
        "measure"
    ]
    on_road = _part_of_line(shape(road["geometry"]), measure, measure)
    off_road = _metres_between((longitude, latitude), on_road.coords[0])
    row = {
        "road": road["name"],
        "km": round(measure / 1000, 3),
        "off_road_m": round(off_road, 1),
        "geometry": on_road,
    }
    return [row], (
        f"The point is at km {measure / 1000:.3f} of {road['name']}, {off_road:.1f} m from it."
    )


def _section(road: dict, from_km: float | None, to_km: float | None) -> tuple[list[dict], str]:
    from shapely.geometry import shape

    road_km = road["total_length"] / 1000
    if from_km is None or to_km is None or not 0 <= from_km < to_km <= road_km:
        raise Refused(
            f"ERROR: section needs from_km below to_km, and the road is {road_km:.3f} km long."
        )
    line = shape(
        ptolemy_json(
            f"/routes/{road['id']}/subline",
            {"from_measure": from_km * 1000, "to_measure": to_km * 1000},
        )
    )
    row = {"road": road["name"], "from_km": from_km, "to_km": to_km, "geometry": line}
    return [row], f"Km {from_km} to {to_km} of {road['name']}, which is {road_km:.3f} km long."


def query_network(
    action: str,
    dataset_id: str,
    start: str = None,
    end: str = None,
    direction: str = "downstream",
    distance_km: float = None,
    road: str = None,
    from_km: float = None,
    to_km: float = None,
    output_filename: str = None,
) -> str:
    """
    Trace, shortest path, reach, separate parts and km positions on the user's own
    pipes, power lines or roads, saved from the viewer.
    """
    try:
        if action == "position":
            rows, answer = _position(_find_road(dataset_id, road), _point(start, "start"))
        elif action == "section":
            rows, answer = _section(_find_road(dataset_id, road), from_km, to_km)
        elif action == "parts":
            rows, answer = _parts(_load_network(dataset_id))
        elif action == "path":
            ends = _point(start, "start"), _point(end, "end")
            rows, answer = _path(_load_network(dataset_id), *ends)
        else:
            point = _point(start, "start")
            network = _load_network(dataset_id)
            rows, answer = (
                _trace(network, point, direction)
                if action == "trace"
                else _reach(network, point, distance_km)
            )
    except Refused as refusal:
        return str(refusal)
    return f"{answer} {_save(rows, dataset_id, action, output_filename)}"


TOOL_FUNCTION = query_network
TOOL_SCHEMA = QueryNetworkArgs

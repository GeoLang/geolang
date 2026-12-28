import json
import math

from src.core.layer_files import read_layer_file
from src.core.utils import tool_input_path

ASSET_ID = "an asset id from list_tilesets, or terrain for the platform's heights"
NOTE_BY_PICK = {
    "raster": f"takes {ASSET_ID}",
    "polygons": "takes the filename of a layer of polygons, not coordinates",
    "features": (
        'takes {"layer": filename, "column": name of a column of numbers}, '
        "and without column every shape is 1"
    ),
    "class_features": (
        'takes {"layer": filename, "column": name of the column with the class} of a layer '
        "of points or polygons"
    ),
}


def _note(setting: dict) -> str | None:
    if setting.get("items", {}).get("x-pick") == "raster":
        return "takes a list of asset ids from list_tilesets"
    return NOTE_BY_PICK.get(setting.get("x-pick"))


def input_notes(op: dict) -> str:
    """How the model fills in the settings that are a raster or a layer, one line each."""
    notes = {name: _note(setting) for name, setting in op["properties"].items()}
    return "".join(f"\n{name} {note}." for name, note in notes.items() if note)


def _layer_in_degrees(name: str, filename):
    if not isinstance(filename, str):
        raise ValueError(f"{name} takes the filename of a layer")
    layer = read_layer_file(tool_input_path(name, filename))
    layer = layer.set_crs("EPSG:4326") if layer.crs is None else layer.to_crs("EPSG:4326")
    return layer[~(layer.geometry.isna() | layer.geometry.is_empty)]


def _polygons(name: str, filename) -> list:
    import shapely

    layer = _layer_in_degrees(name, filename)
    shapes = shapely.force_2d(shapely.get_parts(layer.geometry.values))
    is_polygon = shapely.get_type_id(shapes) == shapely.GeometryType.POLYGON
    if not is_polygon.any():
        raise ValueError(f"{name}: '{filename}' has no polygons")
    return [json.loads(shape)["coordinates"] for shape in shapely.to_geojson(shapes[is_polygon])]


def _layer_and_column(name: str, layer_column):
    if not isinstance(layer_column, dict):
        raise ValueError(f'{name} takes {{"layer": filename, "column": name}}')
    layer = _layer_in_degrees(name, layer_column.get("layer"))
    column = layer_column.get("column")
    if column is None or (column in layer.columns and column != layer.geometry.name):
        return layer, column
    columns = ", ".join(str(known) for known in layer.columns.drop(layer.geometry.name))
    raise ValueError(f"{name}: the layer has no column '{column}', its columns are {columns}")


def _numbered_shapes(name: str, layer_column) -> list[dict]:
    import pandas
    import shapely

    layer, column = _layer_and_column(name, layer_column)
    if column is None:
        numbers = [1.0] * len(layer)
    else:
        numbers = pandas.to_numeric(layer[column], errors="coerce").tolist()
    shapes = shapely.to_geojson(shapely.force_2d(layer.geometry.values))
    numbered = [
        {"value": float(number), "geometry": json.loads(shape)}
        for number, shape in zip(numbers, shapes)
        if math.isfinite(number)
    ]
    if not numbered:
        raise ValueError(f"{name}: no shape has a number in the column '{column}'")
    return numbered


def _class_text(value) -> str:
    # pandas reads whole numbers as floats when a row has none
    is_whole = isinstance(value, float) and value.is_integer()
    return str(int(value) if is_whole else value).strip()


def _classed_shapes(name: str, layer_column) -> list[dict]:
    import shapely

    layer, column = _layer_and_column(name, layer_column)
    if column is None:
        raise ValueError(f"{name} needs column, the name of the column with the class")
    has_class = layer[column].notna() & (layer[column].astype(str).str.strip() != "")
    is_place = layer.geometry.geom_type.isin(["Point", "MultiPoint", "Polygon", "MultiPolygon"])
    places = layer[has_class & is_place]
    if places.empty:
        raise ValueError(f"{name}: no point or polygon has a class in the column '{column}'")
    shapes = shapely.to_geojson(shapely.force_2d(places.geometry.values))
    return [
        {"class": _class_text(value), "geometry": json.loads(shape)}
        for value, shape in zip(places[column], shapes)
    ]


SHAPES_BY_PICK = {
    "polygons": _polygons,
    "features": _numbered_shapes,
    "class_features": _classed_shapes,
}


def settings_with_layers(op: dict, settings: dict) -> dict:
    """The settings with the coordinates of each layer in the place of its filename."""
    filled = dict(settings)
    for name, setting in op["properties"].items():
        shapes_of = SHAPES_BY_PICK.get(setting.get("x-pick"))
        if shapes_of and name in settings:
            filled[name] = shapes_of(name, settings[name])
    return filled


def shapes_left_out(op: dict, settings: dict, filled: dict) -> dict[str, int]:
    """How many shapes of each layer have no class or number, by setting."""
    picks = {name: setting.get("x-pick") for name, setting in op["properties"].items()}
    by_column = [name for name in filled if picks[name] in ("features", "class_features")]
    counts = {
        name: len(_layer_in_degrees(name, settings[name]["layer"])) - len(filled[name])
        for name in by_column
    }
    return {name: count for name, count in counts.items() if count}

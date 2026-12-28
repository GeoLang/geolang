import json

from src.core.layer_files import read_layer_file
from src.core.utils import tool_input_path

NOTE_BY_PICK = {
    "raster": "takes an asset id from list_tilesets, or terrain for the platform's heights",
    "polygons": "takes the filename of a layer of polygons, not coordinates",
}


def _pick(setting: dict) -> str | None:
    return setting.get("x-pick")


def input_notes(op: dict) -> str:
    """How the model fills in the settings that are a raster or a layer, one line each."""
    return "".join(
        f"\n{name} {NOTE_BY_PICK[_pick(setting)]}."
        for name, setting in op["properties"].items()
        if _pick(setting) in NOTE_BY_PICK
    )


def _layer_in_degrees(name: str, filename: str):
    if not isinstance(filename, str):
        raise ValueError(f"{name} takes the filename of a layer")
    layer = read_layer_file(tool_input_path(name, filename))
    layer = layer.set_crs("EPSG:4326") if layer.crs is None else layer.to_crs("EPSG:4326")
    return layer[~(layer.geometry.isna() | layer.geometry.is_empty)]


def _polygons(name: str, filename: str) -> list:
    import shapely

    layer = _layer_in_degrees(name, filename)
    shapes = shapely.force_2d(shapely.get_parts(layer.geometry.values))
    is_polygon = shapely.get_type_id(shapes) == shapely.GeometryType.POLYGON
    if not is_polygon.any():
        raise ValueError(f"{name}: '{filename}' has no polygons")
    return [json.loads(shape)["coordinates"] for shape in shapely.to_geojson(shapes[is_polygon])]


def settings_with_layers(op: dict, settings: dict) -> dict:
    """The settings with the coordinates of each layer in the place of its filename."""
    filled = dict(settings)
    for name, setting in op["properties"].items():
        if _pick(setting) == "polygons" and name in settings:
            filled[name] = _polygons(name, settings[name])
    return filled

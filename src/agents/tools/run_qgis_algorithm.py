import os
import json
import re
from pathlib import Path
from pydantic import BaseModel, Field
from typing import Optional
from src.core.layer_files import (
    DRIVER_BY_SUFFIX,
    read_source_columns,
    source_values,
    write_source_values,
)
from src.core.qgis_session import (
    LAYER_SOURCE_SEPARATOR,
    AlgorithmNotAllowed,
    QgisUnavailable,
    confined_layer_source,
    qgis_session,
    require_allowed_algorithm,
)
from src.core.utils import PathRefused, tool_output_path

# the QGIS parameter types whose value names a file to read
INPUT_FILE_TYPES = frozenset(
    {"source", "vector", "raster", "layer", "multilayer", "mesh", "pointcloud", "file"}
)
# ... and the ones whose value names a file to write
DESTINATION_TYPES = frozenset(
    {
        "sink",
        "vectorDestination",
        "rasterDestination",
        "fileDestination",
        "folderDestination",
        "pointCloudDestination",
        "vectorTileDestination",
    }
)
# these can name files in a form this tool cannot take apart, so a path in one of
# them would reach QGIS unchecked
UNRESOLVABLE_TYPES = frozenset(
    {
        "alignrasterlayers",
        # PROJ opens the grid files a pipeline names
        "coordinateoperation",
        "dxflayers",
        "geometry",
        "idw_interpolation_data",
        "tininputlayers",
        "vectortilewriterlayers",
    }
)
CRS_CODE = r"(?:EPSG|ESRI|IAU_2015|IGNF|OGC):[A-Za-z0-9]+"
NUMBER = r"[-+]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][-+]?[0-9]+)?"
SEPARATOR = " *, *"
OPTIONAL_CRS = rf"(?: *\[{CRS_CODE}\])?"
# QGIS opens any other crs or extent string as a layer, and a PROJ string can name grid files
ACCEPTED_FORM_BY_TYPE = {
    "crs": (
        re.compile(CRS_CODE, re.IGNORECASE),
        "an authority code such as 'EPSG:4326'",
    ),
    "extent": (
        re.compile(SEPARATOR.join([NUMBER] * 4) + OPTIONAL_CRS, re.IGNORECASE),
        "'xmin,xmax,ymin,ymax', with an optional CRS, such as '-80,-79,43,44 [EPSG:4326]'",
    ),
    "point": (
        re.compile(SEPARATOR.join([NUMBER] * 2) + OPTIONAL_CRS, re.IGNORECASE),
        "'x,y', with an optional CRS, such as '-79.4,43.7 [EPSG:4326]'",
    ),
}
# a destination named this is written to a temporary file QGIS picks
TEMPORARY_OUTPUT = "TEMPORARY_OUTPUT"

# the gdal algorithms paste these into the command line they build instead of
# reading them as values, and a token starting with "-" is passed on unquoted,
# so a path written into one reaches GDAL as arguments of its own. The same
# names on a native algorithm go to the raster writer and are left alone.
GDAL_PROVIDER = "gdal"
COMMAND_LINE_PARAMETERS = frozenset({"CREATION_OPTIONS", "EXTRA", "OPTIONS"})


def confined_parameter(key, value, parameter_type):
    """One algorithm parameter, with any file it names resolved to a real file.

    The type comes from the algorithm's own definitions, so a value is treated
    as a filename only where QGIS would open or write one. Guessing it from the
    string refused ordinary values instead: a field calculator FORMULA of
    `"population" / "area"` looks exactly like a path.
    """
    if value is None:
        return value
    if parameter_type in UNRESOLVABLE_TYPES and value != "":
        raise PathRefused(
            f"parameters.{key} can name files in a form this tool cannot confine "
            f"to your own files, so '{key}' cannot be used here."
        )
    if isinstance(value, list):
        return [confined_parameter(key, item, parameter_type) for item in value]
    if parameter_type in ACCEPTED_FORM_BY_TYPE and value != "":
        pattern, accepted_form = ACCEPTED_FORM_BY_TYPE[parameter_type]
        if not isinstance(value, str) or not pattern.fullmatch(value.strip()):
            raise PathRefused(
                f"parameters.{key} must be {accepted_form}, not {json.dumps(value)}"
            )
        return value.strip()
    names_a_file = parameter_type in DESTINATION_TYPES or parameter_type in INPUT_FILE_TYPES
    if names_a_file and not isinstance(value, str):
        raise PathRefused(
            f"parameters.{key} names a file, so it must be a filename written as "
            f"a string, not {type(value).__name__} {json.dumps(value)}"
        )
    if not isinstance(value, str):
        return value
    if parameter_type in DESTINATION_TYPES:
        if value == TEMPORARY_OUTPUT:
            return value
        return tool_output_path(f"parameters.{key}", value)
    if parameter_type not in INPUT_FILE_TYPES:
        return value
    return confined_layer_source(f"parameters.{key}", value)


def confined_parameters(params, parameter_types, command_line_names=frozenset()):
    """Every parameter the caller gave, confined by what the algorithm calls it.

    A name the algorithm does not define is passed through untouched: QGIS
    ignores it, so nothing opens it. A name in `command_line_names` is refused
    outright, because no resolving here would confine a value that is pasted
    into a command line whole. Only the gdal provider has any, so the caller
    passes the empty default for every other one.
    """
    pasted = sorted(
        key
        for key, value in params.items()
        if key in command_line_names and value
    )
    if pasted:
        raise PathRefused(
            f"parameters.{pasted[0]} is passed to gdal as command line options, "
            "so a file named in it would not be confined to your own. Use the "
            "algorithm's own parameters instead."
        )
    return {
        key: confined_parameter(key, value, parameter_types.get(key))
        for key, value in params.items()
    }


def input_source_values(params, parameter_types) -> dict[str, str]:
    source_layers = []
    for key, value in params.items():
        if parameter_types.get(key) not in INPUT_FILE_TYPES or not value:
            continue
        for source in value if isinstance(value, list) else [value]:
            path, _, layer_option = source.partition(LAYER_SOURCE_SEPARATOR)
            if Path(path).suffix.lower() in DRIVER_BY_SUFFIX:
                layer = layer_option.removeprefix("layername=") or None
                source_layers.append(read_source_columns(path, layer))
    return source_values(source_layers)


class RunQGISAlgorithmArgs(BaseModel):
    algorithm_id: str = Field(
        ...,
        description="QGIS algorithm ID, e.g. 'native:buffer' or 'native:clip'.",
    )
    parameters: str = Field(
        ...,
        description=(
            "JSON object of algorithm parameters. Common keys: INPUT (layer to "
            "read), OUTPUT (file to write), DISTANCE (buffer), OVERLAY (clip or "
            "intersection). A layer is named by its filename alone, never a path. "
            'Example: {"INPUT": "places.shp", "DISTANCE": 1000}'
        ),
    )
    output_filename: Optional[str] = Field(
        None,
        description="Output name with extension, no directory.",
    )


def run_qgis_algorithm(
    algorithm_id: str,
    parameters: str,
    output_filename: Optional[str] = None,
) -> str:
    """Run a QGIS vector or raster processing algorithm by ID with JSON parameters.

    Only the algorithms list_qgis_algorithms shows are allowed.

    DISTANCE and other length parameters are in the INPUT layer's CRS units.
    Layers here are usually EPSG:4326, where units are degrees: to buffer in
    metres, first reproject to EPSG:3857 ('native:reprojectlayer'), run the
    buffer, then reproject back to EPSG:4326 for display."""
    import traceback

    try:
        require_allowed_algorithm(algorithm_id)
    except AlgorithmNotAllowed as e:
        return f"❌ {e}"

    try:
        params = json.loads(parameters)
    except Exception as e:
        return f"ERROR: Invalid JSON parameters: {str(e)}"

    if not isinstance(params, dict):
        return "ERROR: parameters must be a JSON object of parameter names to values"

    given_output = params.pop("OUTPUT", None)

    try:
        session = qgis_session()
    except QgisUnavailable as e:
        return f"❌ '{algorithm_id}' failed: {e}"

    if session.processing is None:
        return (
            f"❌ '{algorithm_id}' failed: QGIS processing module is not available "
            f"({session.processing_error}). Use GeoPandas-based tools instead "
            "(e.g. geopandas_api, spatial_join, clip_layer, buffer_clip_dissolve)."
        )

    try:
        # confinement needs the algorithm's parameter definitions, so it cannot
        # run before this point
        algorithm = session.algorithm_by_id(algorithm_id)
        if algorithm is None:
            return (
                f"❌ '{algorithm_id}' is not a QGIS algorithm ID. Give a provider "
                "and a name, e.g. 'native:buffer'."
            )

        parameter_types = {
            definition.name(): definition.type()
            for definition in algorithm.parameterDefinitions()
        }
        command_line_names = (
            COMMAND_LINE_PARAMETERS
            if algorithm.provider().id() == GDAL_PROVIDER
            else frozenset()
        )
        params = confined_parameters(params, parameter_types, command_line_names)

        if output_filename:
            params["OUTPUT"] = tool_output_path("output_filename", output_filename)
        elif given_output:
            params["OUTPUT"] = tool_output_path("parameters.OUTPUT", str(given_output))
        else:
            safe_name = algorithm_id.replace(":", "_").replace("/", "_")
            params["OUTPUT"] = tool_output_path(
                "output_filename", f"{safe_name}_output.gpkg"
            )

        # the output can replace an input file
        values = input_source_values(params, parameter_types)
        result = session.run(algorithm_id, params)

        # native:savefeatures keeps every column, and can add a layer to a file that has others
        if values and algorithm_id != "native:savefeatures":
            for key, written in result.items():
                if (
                    written
                    and parameter_types.get(key) in DESTINATION_TYPES
                    and Path(written).suffix.lower() in DRIVER_BY_SUFFIX
                ):
                    write_source_values(written, values)

        # degrees-vs-metres mistakes produce coordinates far outside lon/lat
        # range and crash the viewer; catch them here so the model can retry
        out_path = result.get("OUTPUT")
        if isinstance(out_path, str) and os.path.exists(out_path):
            try:
                from osgeo import ogr

                ds = ogr.Open(out_path)
                lyr = ds.GetLayer() if ds else None
                srs = lyr.GetSpatialRef() if lyr else None
                if lyr is not None and srs is not None and srs.IsGeographic():
                    minx, maxx, miny, maxy = lyr.GetExtent()
                    if abs(minx) > 180 or abs(maxx) > 180 or abs(miny) > 90 or abs(maxy) > 90:
                        return (
                            f"❌ '{algorithm_id}' produced coordinates outside the valid "
                            f"lon/lat range (extent {minx:.0f}..{maxx:.0f}, {miny:.0f}..{maxy:.0f}): "
                            "distance parameters were applied in degrees. Reproject INPUT to "
                            "EPSG:3857 ('native:reprojectlayer'), rerun, then reproject the "
                            "result back to EPSG:4326."
                        )
            except Exception:
                pass  # validation only; never mask a successful run

        output_lines = [f"  {k}: {v}" for k, v in result.items()]
        return (
            f"✅ '{algorithm_id}' completed successfully!\n"
            f"Outputs:\n" + "\n".join(output_lines)
        )

    except PathRefused as e:
        return f"❌ '{algorithm_id}' refused a parameter: {e}"
    except Exception as e:
        return f"❌ '{algorithm_id}' failed: {str(e)}\n{traceback.format_exc()}"


TOOL_FUNCTION = run_qgis_algorithm
TOOL_SCHEMA = RunQGISAlgorithmArgs

from pydantic import BaseModel, Field
from typing import Optional

from ._tiletopia import tiletopia_url


class ListTilesetsArgs(BaseModel):
    search: Optional[str] = Field(None, description="Name filter for hosted assets.")
    category: Optional[str] = Field(
        None,
        description=(
            "Catalog category: terrain, buildings, imagery, pointcloud, vector, "
            "or weather."
        ),
    )


# viewtopia's nginx rewrites /tiles/ to tiletopia's /api/ on the viewer's origin
TILESET_SHOWN_BY = "data.add_tileset with url /tiles/v1/assets/{asset_id}/tileset.json"
VIEWER_ACTION_BY_ASSET_TYPE = {
    "pointcloud": TILESET_SHOWN_BY,
    "model": TILESET_SHOWN_BY,
    "vector": TILESET_SHOWN_BY,
    "imagery": (
        "data.add_service with type xyz and url "
        "/tiles/v1/assets/{asset_id}/imagery/{{z}}/{{x}}/{{y}}.png and layer_name {name}"
    ),
    "terrain": "terrain.set_asset with asset_id {asset_id}",
}
# tiletopia assets of type model have no field for the source format
IFC_FILE_SUFFIXES = (".ifc", ".ifczip")
IFC_ELEMENTS_REACHED_BY = (
    "query_elements with asset_id {asset_id} answers questions about its elements, "
    "and tileset.select_elements, tileset.isolate_elements, tileset.hide_elements "
    "and tileset.section act on them in the viewer"
)


def asset_line(asset: dict) -> str:
    asset_id = asset["id"]
    asset_type = asset["asset_type"]
    described = (
        f"  • {asset['name']} (id={asset_id}, type={asset_type}, "
        f"status={asset['status']})"
    )
    if asset_type not in VIEWER_ACTION_BY_ASSET_TYPE:
        return f"{described} → no viewer action shows a {asset_type} asset"
    if asset["status"] != "ready":
        return f"{described} → no viewer action shows it until its status is ready"
    shown_by = VIEWER_ACTION_BY_ASSET_TYPE[asset_type].format(
        asset_id=asset_id, name=asset["name"]
    )
    if asset_type == "model" and asset["name"].lower().endswith(IFC_FILE_SUFFIXES):
        elements = IFC_ELEMENTS_REACHED_BY.format(asset_id=asset_id)
        return f"{described} → {shown_by}. {elements}"
    return f"{described} → {shown_by}"


def list_tilesets(search: str = None, category: str = None) -> str:
    """
    List assets on the platform tile server and its open data catalog. Each
    hosted asset line names the viewer action that shows it, with its arguments.
    Use this when the user asks what 3D layers, tilesets, imagery, terrain or
    buildings exist.
    """
    import traceback

    from src.core.user_token import service_headers

    base_url = tiletopia_url()
    headers = service_headers()

    try:
        import requests

        lines = []

        params = {"q": search} if search else {}
        resp = requests.get(
            f"{base_url}/api/v1/assets", params=params, headers=headers, timeout=15
        )
        resp.raise_for_status()
        assets = resp.json()
        if assets:
            lines.append("Hosted assets (TileTopia):")
            lines.extend(asset_line(asset) for asset in assets)

        cat_params = {"category": category} if category else {}
        resp = requests.get(
            f"{base_url}/api/v1/catalog", params=cat_params, headers=headers, timeout=15
        )
        resp.raise_for_status()
        catalog = [d for d in resp.json() if d.get("enabled", True)]
        if catalog:
            lines.append("Open data catalog:")
            for d in catalog:
                lines.append(
                    f"  • {d.get('name')} ({d.get('category')}, {d.get('provider')}) "
                    f"→ url: {d.get('url')}"
                )

        if not lines:
            return "No tilesets available: TileTopia has no hosted assets or catalog entries."

        lines.append(
            "Show a hosted asset with viewer_control(action='run'), the viewer "
            "action named on its line and those arguments."
        )
        return "\n".join(lines)

    except Exception as e:
        return f"TileTopia listing failed: {str(e)}\n{traceback.format_exc()}"


TOOL_FUNCTION = list_tilesets
TOOL_SCHEMA = ListTilesetsArgs

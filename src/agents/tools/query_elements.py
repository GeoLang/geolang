import json
from itertools import islice
from typing import Literal, Optional
from urllib.parse import quote

import httpx
from pydantic import BaseModel, Field

from src.core.user_token import service_headers

from ._tiletopia import tiletopia_url

MAXIMUM_AGGREGATED_KEYS = 5


class QueryElementsArgs(BaseModel):
    asset_id: str
    action: Literal["properties", "aggregate", "list", "search", "get"]
    filter: Optional[str] = None
    search: Optional[str] = None
    element_id: Optional[str] = None
    property_keys: Optional[list[str]] = Field(None, max_length=MAXIMUM_AGGREGATED_KEYS)
    group_by: Optional[str] = None
    continuation_token: Optional[str] = None


class ElementRequestFailed(Exception):
    pass


# tiletopia stops a query at ten seconds
REQUEST_TIMEOUT_SECONDS = 15


def _element_route(asset_id: str, route: str, parameters: dict) -> dict:
    url = f"{tiletopia_url()}/v1/assets/{quote(asset_id, safe='')}/elements{route}"
    # httpx sends None values as empty parameters
    sent = {key: value for key, value in parameters.items() if value is not None}
    try:
        response = httpx.get(
            url, params=sent, headers=service_headers(), timeout=REQUEST_TIMEOUT_SECONDS
        )
    except httpx.HTTPError as error:
        raise ElementRequestFailed(f"tiletopia was not reached: {error}") from error
    # tiletopia's auth middleware answers 401 with an empty body
    if response.status_code == 401:
        raise ElementRequestFailed(
            "tiletopia answered 401: this call carries no valid platform token."
        )
    if response.status_code != 200:
        raise ElementRequestFailed(
            f"tiletopia answered {response.status_code}: {response.text}"
        )
    return response.json()


def _counted_token(continuation_token: str) -> tuple[int, str]:
    count, separator, server_token = continuation_token.partition(":")
    if not separator or not count.isdigit():
        raise ElementRequestFailed(
            "continuation_token must be passed back exactly as an answer gave it."
        )
    return int(count), server_token


MAXIMUM_KEYS_REPORTED = 200
KEYS_READ_FOR_A_KEY_SEARCH = 1000
FILTER_SYNTAX_NOTE = (
    "Filter conditions in one object combine with AND. Operators: $and $or $eq $ne $in "
    "$like (% is any text, _ one character) $gt $gte $lt $lte. $eq null matches elements "
    "without the key, $ne null elements with it. Root fields @label @classFullName @id "
    "@storey take only string $eq $ne $in $like. IFC2X3 files keep classes such as "
    "IfcWallStandardCase, so match a class with $like, such as IfcWall%. A text value "
    "such as a fire rating may be empty or NONE: check the values with action aggregate "
    "and group_by on the key."
)


def _property_keys(
    asset_id: str, key_text: str | None, continuation_token: str | None
) -> dict:
    page = _counted_token(continuation_token)[0] if continuation_token else 1
    limit = KEYS_READ_FOR_A_KEY_SEARCH if key_text else MAXIMUM_KEYS_REPORTED
    body = _element_route(asset_id, "/properties", {"limit": limit, "page": page})
    matching = body["items"]
    if key_text:
        wanted = key_text.lower()
        matching = [item for item in matching if wanted in item["name"].lower()]
    keys_read = min(page * limit, body["total"])
    answer = {
        "total_keys": body["total"],
        "keys_read": keys_read,
        "keys_not_read": body["total"] - keys_read,
        "matching_keys": len(matching),
        "matching_keys_not_returned": max(0, len(matching) - MAXIMUM_KEYS_REPORTED),
        "keys": matching[:MAXIMUM_KEYS_REPORTED],
        "note": FILTER_SYNTAX_NOTE,
    }
    if keys_read < body["total"]:
        answer["continuation_token"] = f"{page + 1}:"
    return answer


MAXIMUM_GROUPS_REPORTED = 100
AGGREGATE_UNITS_NOTE = (
    "sum, min, max and avg use the numbers as the file wrote them, with no unit and "
    "no conversion. Read units with action get on an element holding the key before "
    "stating a figure. If elements report different units, say so and give no single "
    "total. count below total means elements with no number were left out: say so."
)


def _aggregate_elements(
    asset_id: str,
    element_filter: str | None,
    property_keys: list[str] | None,
    group_by: str | None,
) -> dict:
    aggregations = json.dumps(property_keys) if property_keys else None
    body = _element_route(
        asset_id,
        "/aggregate",
        {"filter": element_filter, "aggregations": aggregations, "groupBy": group_by},
    )
    answer = dict(body)
    if property_keys:
        answer["note"] = AGGREGATE_UNITS_NOTE
    if group_by:
        groups = body["groups"]
        answer["groups"] = groups[:MAXIMUM_GROUPS_REPORTED]
        answer["groups_total"] = len(groups)
        answer["groups_not_returned"] = max(0, len(groups) - MAXIMUM_GROUPS_REPORTED)
    return answer


MAXIMUM_ELEMENTS_PER_PAGE = 100
LISTED_ELEMENT_FIELDS = ("id", "label", "ifcClass", "storey")


def _list_elements(
    asset_id: str, element_filter: str | None, continuation_token: str | None
) -> dict:
    returned_before, server_token = (
        _counted_token(continuation_token) if continuation_token else (0, None)
    )
    body = _element_route(
        asset_id,
        "",
        {
            "filter": element_filter,
            "top": MAXIMUM_ELEMENTS_PER_PAGE,
            "continuationToken": server_token,
        },
    )
    returned = returned_before + len(body["items"])
    answer = {
        "total": body["total"],
        "returned_so_far": returned,
        "not_yet_returned": body["total"] - returned,
        "elements": [
            {field: item[field] for field in LISTED_ELEMENT_FIELDS}
            for item in body["items"]
        ],
    }
    if "continuationToken" in body:
        answer["continuation_token"] = f"{returned}:{body['continuationToken']}"
    if body["total"] == 0:
        answer["note"] = (
            "Nothing matches. Values must match exactly: check the spelling with "
            "action aggregate and group_by on that key."
        )
    return answer


SEARCH_COUNT_NOTE = (
    "returned counts this page only, and search reports no count of all matches. "
    "For a count use list or aggregate with a filter."
)


def _search_elements(
    asset_id: str, search: str, continuation_token: str | None
) -> dict:
    body = _element_route(
        asset_id,
        "/search",
        {"search": search, "continuationToken": continuation_token},
    )
    answer = {
        "returned": len(body["items"]),
        "more_exist": "continuationToken" in body,
        "note": SEARCH_COUNT_NOTE,
        "elements": [
            {
                "id": item["id"],
                "label": item["properties"].get("userLabel"),
                "ifcClass": item["properties"]["className"],
            }
            for item in body["items"]
        ],
    }
    if "continuationToken" in body:
        answer["continuation_token"] = body["continuationToken"]
    return answer


MAXIMUM_PROPERTIES_REPORTED = 200


def _read_element(
    asset_id: str, element_id: str, property_keys: list[str] | None
) -> dict:
    # GlobalIds may hold a dollar sign
    body = _element_route(asset_id, f"/{quote(element_id, safe='')}", {})
    properties = body["properties"]
    if property_keys:
        properties = {
            key: value for key, value in properties.items() if key in property_keys
        }
    returned = dict(islice(properties.items(), MAXIMUM_PROPERTIES_REPORTED))
    answer = {
        **body,
        "properties": returned,
        "properties_total": len(properties),
        "properties_not_returned": len(properties) - len(returned),
    }
    if len(returned) < len(properties):
        answer["note"] = "Pass property_keys to read the keys left out."
    return answer


def query_elements(
    asset_id: str,
    action: str,
    filter: str = None,
    search: str = None,
    element_id: str = None,
    property_keys: list[str] = None,
    group_by: str = None,
    continuation_token: str = None,
) -> str:
    """
    Query the elements of an IFC model. properties lists its property keys and search
    narrows them: never guess a key. aggregate gives counts per group_by, @storey lists
    storey names, and sums for property_keys. list gives ids, total and how many are
    left. search is free text with no total. get reads one element_id with units.
    filter is JSON text: {"@classFullName":{"$like":"IfcWall%"},"@storey":"Level 3"}.
    Numbers are in the file's unit. aggregate adds them raw: read units with get, state
    them, and never present a sum across different units as one number.
    """
    if action == "search" and not search:
        return "ERROR: action search needs search, the terms to find."
    if action == "get" and not element_id:
        return "ERROR: action get needs element_id."

    run_action = {
        "properties": lambda: _property_keys(asset_id, search, continuation_token),
        "aggregate": lambda: _aggregate_elements(
            asset_id, filter, property_keys, group_by
        ),
        "list": lambda: _list_elements(asset_id, filter, continuation_token),
        "search": lambda: _search_elements(asset_id, search, continuation_token),
        "get": lambda: _read_element(asset_id, element_id, property_keys),
    }[action]
    try:
        return json.dumps(run_action())
    except ElementRequestFailed as error:
        return f"ERROR: {error}"


TOOL_FUNCTION = query_elements
TOOL_SCHEMA = QueryElementsArgs

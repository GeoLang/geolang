import json

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from src.agents.tools.query_elements import (
    MAXIMUM_ELEMENTS_PER_PAGE,
    MAXIMUM_GROUPS_REPORTED,
    MAXIMUM_KEYS_REPORTED,
    MAXIMUM_PROPERTIES_REPORTED,
    query_elements,
)
from src.api import server
from src.core.tool_executor import TILETOPIA_READ_SCOPE, required_tool_scopes
from src.core.user_token import user_token_scope

TILETOPIA_URL = "http://tiletopia:3000"
ASSET_ID = "6f1c2a7e-3b4d-4e5f-8a9b-0c1d2e3f4a5b"
ELEMENTS_PATH = f"/v1/assets/{ASSET_ID}/elements"
DOLLAR_ELEMENT_ID = "2O2Fr$t4X7Zf8NOew3FLOH"
FIRE_DOORS_FILTER = (
    '{"@classFullName":"IfcDoor","Pset_DoorCommon.FireRating":{"$ne":null}}'
)
LENGTH_KEY = "Qto_WallBaseQuantities.Length"


@pytest.fixture(autouse=True)
def tiletopia_at_a_known_url(monkeypatch):
    monkeypatch.setenv("TILETOPIA_URL", TILETOPIA_URL)


def run_tool(response, token="caller.jwt", **arguments):
    with respx.mock() as mock:
        route = mock.get(url__startswith=TILETOPIA_URL).mock(return_value=response)
        with user_token_scope(token):
            result = query_elements(asset_id=ASSET_ID, **arguments)
    return result, route.calls.last.request


def listed_element(number):
    return {
        "id": f"element-{number}",
        "label": f"Door {number}",
        "location": {
            "center": {"longitude": -71.0, "latitude": 42.3, "height": 12.5},
            "radius": 4.2,
        },
        "ifcClass": "IfcDoor",
        "storey": "Level 3",
    }


def list_page(total, numbers, server_token=None):
    body = {"items": [listed_element(n) for n in numbers], "total": total}
    if server_token:
        body["continuationToken"] = server_token
    return httpx.Response(200, json=body)


def test_a_filter_reaches_the_list_route_unchanged():
    _, request = run_tool(list_page(1, [1]), action="list", filter=FIRE_DOORS_FILTER)

    assert request.url.path == ELEMENTS_PATH
    assert request.url.params["filter"] == FIRE_DOORS_FILTER
    assert request.url.params["top"] == str(MAXIMUM_ELEMENTS_PER_PAGE)
    assert "continuationToken" not in request.url.params


def test_a_filter_reaches_the_aggregate_route_unchanged():
    body = {"total": 2, "aggregations": [], "groups": []}
    _, request = run_tool(
        httpx.Response(200, json=body),
        action="aggregate",
        filter=FIRE_DOORS_FILTER,
        group_by="@storey",
    )

    assert request.url.path == f"{ELEMENTS_PATH}/aggregate"
    assert request.url.params["filter"] == FIRE_DOORS_FILTER
    assert request.url.params["groupBy"] == "@storey"
    assert "aggregations" not in request.url.params


def test_a_filter_error_comes_back_unchanged():
    refusal = '{"code": "INVALID_FILTER", "message": "unknown operator $near"}'

    result, _ = run_tool(
        httpx.Response(400, text=refusal), action="list", filter='{"x":{"$near":1}}'
    )

    assert result == f"ERROR: tiletopia answered 400: {refusal}"


def test_an_asset_with_no_element_store_is_reported_in_tiletopias_words():
    refusal = json.dumps(
        {
            "code": "ASSET_HAS_NO_ELEMENT_STORE",
            "message": "Only an IFC model that finished tiling has an element store.",
        }
    )

    result, _ = run_tool(httpx.Response(404, text=refusal), action="properties")

    assert result == f"ERROR: tiletopia answered 404: {refusal}"


def test_a_refused_token_says_what_the_empty_401_means():
    result, _ = run_tool(httpx.Response(401), token=None, action="properties")

    assert result.startswith("ERROR: tiletopia answered 401")
    assert "token" in result


def test_the_callers_bearer_reaches_tiletopia():
    _, request = run_tool(list_page(0, []), token="scoped.jwt", action="list")

    assert request.headers["Authorization"] == "Bearer scoped.jwt"


def test_the_tool_token_carries_the_scope_tiletopia_requires_for_a_read():
    assert required_tool_scopes("query_elements") == (TILETOPIA_READ_SCOPE,)


def test_a_cut_off_list_says_how_many_more_exist():
    numbers = range(MAXIMUM_ELEMENTS_PER_PAGE)
    result, _ = run_tool(list_page(240, numbers, "4182"), action="list")
    parsed = json.loads(result)

    assert parsed["total"] == 240
    assert parsed["returned_so_far"] == 100
    assert parsed["not_yet_returned"] == 140
    assert parsed["continuation_token"] == "100:4182"
    assert len(parsed["elements"]) == 100


def test_the_next_page_counts_what_earlier_pages_returned():
    numbers = range(MAXIMUM_ELEMENTS_PER_PAGE)
    result, request = run_tool(
        list_page(240, numbers, "8364"), action="list", continuation_token="100:4182"
    )
    parsed = json.loads(result)

    assert request.url.params["continuationToken"] == "4182"
    assert parsed["returned_so_far"] == 200
    assert parsed["not_yet_returned"] == 40
    assert parsed["continuation_token"] == "200:8364"


def test_the_last_page_has_no_token_and_nothing_left():
    result, _ = run_tool(
        list_page(240, range(40)), action="list", continuation_token="200:8364"
    )
    parsed = json.loads(result)

    assert parsed["not_yet_returned"] == 0
    assert "continuation_token" not in parsed


def test_a_mangled_token_is_refused_before_any_request():
    result = query_elements(asset_id=ASSET_ID, action="list", continuation_token="4182")

    assert result.startswith("ERROR: continuation_token")


def test_listed_elements_leave_out_their_location():
    result, _ = run_tool(list_page(1, [1]), action="list")

    assert json.loads(result)["elements"] == [
        {
            "id": "element-1",
            "label": "Door 1",
            "ifcClass": "IfcDoor",
            "storey": "Level 3",
        }
    ]


def test_an_empty_list_says_how_to_check_the_spelling():
    result, _ = run_tool(
        list_page(0, []), action="list", filter='{"@storey":"Level 3"}'
    )
    parsed = json.loads(result)

    assert parsed["total"] == 0
    assert "group_by" in parsed["note"]


def test_a_search_answer_never_calls_its_page_size_a_total():
    body = {
        "items": [
            {
                "id": "element-1",
                "properties": {"className": "IfcDoor", "userLabel": "Door 1"},
            },
            {"id": "element-2", "properties": {"className": "IfcDoor"}},
        ],
        "total": 2,
        "continuationToken": "50",
    }
    result, request = run_tool(
        httpx.Response(200, json=body), action="search", search="door"
    )
    parsed = json.loads(result)

    assert request.url.path == f"{ELEMENTS_PATH}/search"
    assert request.url.params["search"] == "door"
    assert "total" not in parsed
    assert parsed["returned"] == 2
    assert parsed["more_exist"] is True
    assert parsed["continuation_token"] == "50"
    assert parsed["elements"][1] == {
        "id": "element-2",
        "label": None,
        "ifcClass": "IfcDoor",
    }


def test_search_without_terms_is_refused_before_any_request():
    result = query_elements(asset_id=ASSET_ID, action="search")

    assert result.startswith("ERROR: action search needs search")


def test_aggregate_sends_keys_as_a_json_array_and_warns_about_units():
    length = {
        "propertyKey": LENGTH_KEY,
        "count": 24,
        "min": 2400,
        "max": 8100,
        "avg": 3700,
        "sum": 88800,
    }
    body = {
        "total": 24,
        "aggregations": [length],
        "groups": [{"value": "Level 1", "total": 24, "aggregations": [length]}],
    }
    result, request = run_tool(
        httpx.Response(200, json=body),
        action="aggregate",
        property_keys=[LENGTH_KEY],
        group_by="@storey",
    )
    parsed = json.loads(result)

    assert json.loads(request.url.params["aggregations"]) == [LENGTH_KEY]
    assert parsed["aggregations"] == [length]
    assert parsed["groups"][0]["aggregations"] == [length]
    assert "different units" in parsed["note"]
    assert "count below total" in parsed["note"]


def test_a_count_per_group_carries_no_units_note():
    body = {
        "total": 2,
        "aggregations": [],
        "groups": [{"value": "Level 3", "total": 2, "aggregations": []}],
    }
    result, _ = run_tool(
        httpx.Response(200, json=body), action="aggregate", group_by="@storey"
    )

    assert "note" not in json.loads(result)


def test_groups_past_the_bound_are_counted():
    groups = [
        {"value": f"Type {n}", "total": 1, "aggregations": []}
        for n in range(MAXIMUM_GROUPS_REPORTED + 7)
    ]
    body = {"total": len(groups), "aggregations": [], "groups": groups}
    result, _ = run_tool(
        httpx.Response(200, json=body), action="aggregate", group_by="Type.Name"
    )
    parsed = json.loads(result)

    assert len(parsed["groups"]) == MAXIMUM_GROUPS_REPORTED
    assert parsed["groups_total"] == MAXIMUM_GROUPS_REPORTED + 7
    assert parsed["groups_not_returned"] == 7


def element_with_properties(count):
    return {
        "id": DOLLAR_ELEMENT_ID,
        "label": "Wall 1",
        "ifcClass": "IfcWall",
        "storey": "Level 1",
        "parentId": "parent",
        "properties": {
            f"Pset_A.Key{n}": {"displayValue": "3000 mm", "value": 3000, "units": "mm"}
            for n in range(count)
        },
    }


def test_get_percent_encodes_the_element_id_in_the_path():
    result, request = run_tool(
        httpx.Response(200, json=element_with_properties(1)),
        action="get",
        element_id=DOLLAR_ELEMENT_ID,
    )
    parsed = json.loads(result)

    assert request.url.raw_path.decode().endswith("/elements/2O2Fr%24t4X7Zf8NOew3FLOH")
    assert parsed["properties"]["Pset_A.Key0"]["units"] == "mm"


def test_get_says_how_many_properties_it_left_out():
    result, _ = run_tool(
        httpx.Response(
            200, json=element_with_properties(MAXIMUM_PROPERTIES_REPORTED + 3)
        ),
        action="get",
        element_id=DOLLAR_ELEMENT_ID,
    )
    parsed = json.loads(result)

    assert len(parsed["properties"]) == MAXIMUM_PROPERTIES_REPORTED
    assert parsed["properties_total"] == MAXIMUM_PROPERTIES_REPORTED + 3
    assert parsed["properties_not_returned"] == 3
    assert "property_keys" in parsed["note"]


def test_get_keeps_only_the_keys_asked_for():
    result, _ = run_tool(
        httpx.Response(200, json=element_with_properties(5)),
        action="get",
        element_id=DOLLAR_ELEMENT_ID,
        property_keys=["Pset_A.Key3"],
    )
    parsed = json.loads(result)

    assert list(parsed["properties"]) == ["Pset_A.Key3"]
    assert parsed["properties_not_returned"] == 0


def test_get_without_an_id_is_refused_before_any_request():
    result = query_elements(asset_id=ASSET_ID, action="get")

    assert result.startswith("ERROR: action get needs element_id")


def key_items(count):
    return [{"name": f"Pset_A.Key{n:04}", "type": "string"} for n in range(count)]


def test_properties_page_through_every_key():
    body = {"items": key_items(MAXIMUM_KEYS_REPORTED), "total": 450}
    result, request = run_tool(httpx.Response(200, json=body), action="properties")
    parsed = json.loads(result)

    assert request.url.path == f"{ELEMENTS_PATH}/properties"
    assert request.url.params["limit"] == str(MAXIMUM_KEYS_REPORTED)
    assert request.url.params["page"] == "1"
    assert parsed["total_keys"] == 450
    assert parsed["keys_not_read"] == 250
    assert parsed["continuation_token"] == "2:"
    assert "$like" in parsed["note"]


def test_the_next_page_of_properties_is_the_one_asked_for():
    body = {"items": key_items(50), "total": 450}
    result, request = run_tool(
        httpx.Response(200, json=body), action="properties", continuation_token="3:"
    )
    parsed = json.loads(result)

    assert request.url.params["page"] == "3"
    assert parsed["keys_not_read"] == 0
    assert "continuation_token" not in parsed


def test_a_key_search_keeps_matching_keys_case_insensitively():
    body = {
        "items": [
            {"name": "Pset_DoorCommon.FireRating", "type": "string"},
            {"name": "Pset_DoorCommon.Reference", "type": "string"},
        ],
        "total": 2,
    }
    result, _ = run_tool(
        httpx.Response(200, json=body), action="properties", search="fire"
    )
    parsed = json.loads(result)

    assert parsed["keys"] == [{"name": "Pset_DoorCommon.FireRating", "type": "string"}]
    assert parsed["matching_keys"] == 1
    assert parsed["total_keys"] == 2


def test_a_key_search_says_how_many_matches_it_left_out():
    count = MAXIMUM_KEYS_REPORTED + 5
    body = {"items": key_items(count), "total": count}
    result, _ = run_tool(
        httpx.Response(200, json=body), action="properties", search="pset"
    )
    parsed = json.loads(result)

    assert len(parsed["keys"]) == MAXIMUM_KEYS_REPORTED
    assert parsed["matching_keys_not_returned"] == 5


def test_the_manifest_lists_the_tool_with_its_units_rule():
    manifest = TestClient(server.app).get("/tools").json()["tools"]
    tool = next(entry for entry in manifest if entry["name"] == "query_elements")

    assert set(tool["parameters"]["required"]) == {"asset_id", "action"}
    assert tool["parameters"]["properties"]["action"]["enum"] == [
        "properties",
        "aggregate",
        "list",
        "search",
        "get",
    ]
    assert "different units" in tool["description"]

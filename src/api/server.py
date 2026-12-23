import inspect
import io
import json
import logging
import os
import re
import secrets
import tempfile
import uuid

import asyncio
import zipfile
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from threading import Event, Thread

from typing import Annotated
from urllib.parse import quote

from fastapi import (
    Depends,
    FastAPI,
    Header,
    HTTPException,
    Request,
    Response,
    status,
)
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ValidationError
from starlette.datastructures import UploadFile
from starlette.routing import Route

from ag_ui.core import (
    CustomEvent,
    EventType,
    RunAgentInput,
    RunErrorEvent,
    RunFinishedEvent,
    RunStartedEvent,
    TextMessageContentEvent,
    TextMessageEndEvent,
    TextMessageStartEvent,
)
from ag_ui.encoder import EventEncoder

import anyio.to_thread
import httpx

from src.core.layer_files import (
    SHAPEFILE_SUFFIX,
    read_layer_file,
    replace_geopackage,
)
from src.agents.agent_manager import approval_route_only, load_external_tools
from src.agents.workflows import get_progress_text, infer_ui_spec_from_text
from src.api.live_document import (
    DOCUMENT_HEADER,
    LAYER_DATA_SUFFIX,
    LIVE_DATA_PATH,
    LIVE_DATA_TOKEN_PATTERN,
)
from src.api.map_exports import MAXIMUM_EXPORT_SIDE_PIXELS, run_map_export
from src.api.mcp_server import MCP_PATH, create_mcp_app
from src.api.outputs_retention import sweep_periodically
from src.api.tool_run_limits import ToolRunRefused
from src.api.upload_limits import (
    BYTES_PER_MEGABYTE,
    UploadBudget,
    UploadLimits,
    bounded_request,
    checked_unzipped_bytes,
    checked_upload_bytes,
    require_undamaged_zip,
    save_upload,
    upload_form,
)
from src.api.viewer_state import run_fields
from src.core.auth import (
    MAXIMUM_MCP_TOKEN_LIFETIME_SECONDS,
    SECRET_ENV,
    authentication_disabled,
    platform_auth,
    platform_claims,
    require_configuration,
    require_platform_token,
    sign_mcp_token,
)
from src.core.bound_document import (
    bound_document_scope,
    current_bound_document,
    document_id_of,
)
from src.core.geodesic import geodesic_area_km2
from src.core.markers import (
    PLAN_MARKER,
    RUN_MARKER,
    UI_SPEC_MARKER,
    VIEWER_COMMAND_MARKER,
    marker_payloads,
)
from src.core.tool_executor import (
    TOOL_CALL_THREADS,
    caller_disconnected_event,
    execute_tool,
    report_configuration,
)
from src.core.tool_failures import is_tool_failure
from src.core.user_token import bearer_token, user_token_scope
from src.core.utils import (
    CATALOGUE_NAME,
    EXEC_DIR,
    LIVE_DATA_DIR,
    SIBYL_URL,
    PathRefused,
    allowed_roots,
    caller_outputs_dir,
    caller_user_data_dir,
    current_caller_directory,
    layer_search_dirs,
    load_catalogue,
    load_share,
    name_candidates,
    path_inside_directory,
    preload_geo_stack,
    resolve_under,
    save_catalogue,
    save_share,
    split_all_shares_file,
)

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# sibyl owns the agent loop and session history, geolang runs the tools
SIBYL_TIMEOUT = 30.0
# their results name files from earlier runs, which no map of this run should load
OUTPUT_LISTING_TOOLS = frozenset({"list_outputs"})


def _slim_schema(node):
    """strip pydantic boilerplate the model doesn't need: titles, anyOf-null wrappers, null defaults"""
    if isinstance(node, dict):
        options = [o for o in node.get("anyOf", []) if o != {"type": "null"}]
        if len(options) == 1:
            del node["anyOf"]
            node.update(options[0])
        node.pop("title", None)
        if "default" in node and node["default"] is None:
            del node["default"]
        for key, child in node.items():
            # properties and $defs keys are parameter names, a parameter named title must survive
            if key in ("properties", "$defs") and isinstance(child, dict):
                for schema in child.values():
                    _slim_schema(schema)
            else:
                _slim_schema(child)
    elif isinstance(node, list):
        for child in node:
            _slim_schema(child)
    return node


def offered_tools() -> list[tuple]:
    """The tools the manifest advertises and `POST /tools/{name}` dispatches.

    Everything except the approval route's own tool: that one records a person
    pressing approve, so a caller that could ask a tool route for it would never
    have had to press anything.
    """
    return [
        (func, schema)
        for func, schema in load_external_tools()
        if not approval_route_only(func)
    ]


def tool_manifest() -> list[dict]:
    """What geolang can run and with which arguments, one entry per tool."""
    tools = []
    for func, schema in offered_tools():
        if schema is None:
            logger.warning(f"Tool {func.__name__} has no TOOL_SCHEMA, skipping")
            continue
        tools.append(
            {
                "name": func.__name__,
                "description": inspect.getdoc(func) or "",
                "parameters": _slim_schema(schema.model_json_schema()),
            }
        )
    return tools


MAXIMUM_GEOJSON_SOURCE_BYTES = 100 * BYTES_PER_MEGABYTE


def layer_geojson(filename: str) -> dict | None:
    """A named layer file as GeoJSON, or None when no such file is in the tree.

    The one place that turns a layer name into features: the `/geojson` route
    and the live document bridge both read through it, so what may be read
    cannot drift between them.
    """

    path = resolve_under(
        name_candidates(filename), layer_search_dirs(), allowed_roots()
    )
    if not path:
        return None
    if os.path.getsize(path) > MAXIMUM_GEOJSON_SOURCE_BYTES:
        raise HTTPException(
            status.HTTP_413_CONTENT_TOO_LARGE,
            f"{os.path.basename(path)} is too large to draw as GeoJSON, the limit is "
            f"{MAXIMUM_GEOJSON_SOURCE_BYTES // BYTES_PER_MEGABYTE} megabytes",
        )
    gdf = read_layer_file(path)
    if gdf.crs and gdf.crs.to_epsg() != 4326:
        gdf = gdf.to_crs("EPSG:4326")
    return json.loads(gdf.to_json())


mcp_app, mcp_session_manager = create_mcp_app(tool_manifest, layer_geojson)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    anyio.to_thread.current_default_thread_limiter().total_tokens = TOOL_CALL_THREADS
    # shapely stays half imported when the preload thread imports it at the same time
    load_external_tools()
    Thread(target=preload_geo_stack, daemon=True).start()
    split_all_shares_file()
    # not in the executor, which mounts the same volume: one deleter is enough
    retention = asyncio.create_task(sweep_periodically())
    try:
        async with mcp_session_manager.run():
            yield
    finally:
        retention.cancel()


CORS_ORIGINS_ENV = "CORS_ORIGINS"


def cors_origins() -> list[str]:
    """The origins a browser may call this API from, as configured.

    Named origins, comma separated. With the gate on the variable is required
    and `*` is refused: a wildcard plus credentials is every page the user
    visits able to spend their token.
    """
    configured = [
        origin.strip()
        for origin in os.environ.get(CORS_ORIGINS_ENV, "").split(",")
        if origin.strip()
    ]
    if authentication_disabled():
        return configured or ["*"]
    if not configured:
        raise RuntimeError(
            f"{CORS_ORIGINS_ENV} is not set. Name the browser origins that may "
            "call this API, comma separated. Behind the platform proxy that is "
            "the public origin the viewer is served from."
        )
    if "*" in configured:
        raise RuntimeError(
            f"{CORS_ORIGINS_ENV} may not be '*' while {SECRET_ENV} is set: a "
            "wildcard origin lets any page a signed-in user visits spend their "
            "token here."
        )
    return configured


require_configuration()
report_configuration()
upload_limits = UploadLimits.from_environment()
upload_budget = UploadBudget.from_environment()

app = FastAPI(title="GeoLang API", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins(),
    allow_methods=["*"],
    allow_headers=["*"],
)

# a raw ASGI endpoint, not a FastAPI route: the MCP app answers POST, GET and
# DELETE on the one path and carries its own bearer gate
app.router.routes.append(Route(MCP_PATH, endpoint=mcp_app))


async def sibyl_request(
    method: str, path: str, authorization: str | None = None, **kwargs
) -> httpx.Response:
    """Call sibyl as the caller, turning an unreachable service into a 503.

    The bearer decides which sessions the call can reach, so a route that does
    not pass one along reaches none of them.
    """
    headers = {"Authorization": authorization} if authorization else None
    try:
        async with httpx.AsyncClient(
            base_url=SIBYL_URL, timeout=SIBYL_TIMEOUT
        ) as client:
            return await client.request(method, path, headers=headers, **kwargs)
    except httpx.HTTPError as e:
        raise HTTPException(
            status_code=503, detail=f"Agent service unreachable: {e}"
        )


async def notify_agent(
    text: str, thread_id: str | None, authorization: str | None
) -> str | None:
    # None when the note is in the session or no session was named, otherwise why it is not
    if not thread_id:
        return None
    try:
        response = await sibyl_request(
            "POST",
            f"/sessions/{quote(thread_id, safe='')}/messages",
            authorization,
            json={"content": text},
        )
    except HTTPException as e:
        failure = e.detail
    else:
        if response.is_success:
            return None
        failure = f"Agent service answered HTTP {response.status_code}"
        if response.status_code == status.HTTP_404_NOT_FOUND:
            failure = "The chat session has expired or was deleted"
    logger.warning(f"Could not notify agent: {failure}")
    return failure


@app.get("/tools")
def list_tools():
    """Tool manifest for sibyl: what it can call and with which arguments."""
    return {"tools": tool_manifest()}


class McpTokenRequest(BaseModel):
    lifetime_seconds: int = Field(
        MAXIMUM_MCP_TOKEN_LIFETIME_SECONDS,
        gt=0,
        le=MAXIMUM_MCP_TOKEN_LIFETIME_SECONDS,
        description="How long the token stays valid, up to 30 days.",
    )


@app.post("/mcp/token")
def mint_mcp_token(
    request: McpTokenRequest,
    authorization: Annotated[str | None, Header()] = None,
):
    """Mint the token an outside MCP client authenticates with.

    Signed for the caller, so the agent acts as them and nobody else. The source
    role is kept in a private claim so an exchanged tool token cannot exceed it.
    """
    token = bearer_token(authorization)
    require_platform_token(token)

    claims = platform_claims(token)
    if claims is None or not claims.get("sub"):
        raise HTTPException(
            status_code=503,
            detail=f"minting needs {SECRET_ENV} set and a caller with a subject",
        )

    minted = sign_mcp_token(
        str(claims["sub"]),
        str(claims.get("name") or ""),
        str(claims.get("role") or ""),
        request.lifetime_seconds,
    )
    # read back through the verifying decode, so the expiry reported is the one
    # in the token rather than one computed a second earlier
    return {"token": minted, "expires_at": platform_claims(minted)["exp"]}


class ToolCallRequest(BaseModel):
    args: dict = {}
    # Set by callers that run a tool outside the model's turn, such as the
    # viewer's plan-approval button: the result is appended to the sibyl session
    # so the model knows it happened. sibyl itself never sets it, which is what
    # keeps a run the model asked for from being reported back to it twice.
    notify: bool = False
    # the sibyl session the note goes to. Without one there is no note at all
    thread_id: str | None = None


# sync so FastAPI runs it in the threadpool: tools block for minutes
def unknown_tool_detail(name: str) -> str:
    how_to_run = (
        f"Run it with the viewer_control tool, action 'run' and name '{name}', "
        "with its parameters as further fields of that call."
    )
    if "." in name:
        return f"Unknown tool: {name} is a viewer action, not a tool. {how_to_run}"
    # this route never sees the viewer catalogue
    return f"Unknown tool: {name}. If 'Viewer actions' lists {name}, it is not a tool. {how_to_run}"


@app.post("/tools/{name}")
def run_tool(
    name: str,
    request: ToolCallRequest,
    caller_disconnected: Annotated[Event, Depends(caller_disconnected_event)],
    authorization: Annotated[str | None, Header()] = None,
    document: Annotated[str | None, Header(alias=DOCUMENT_HEADER)] = None,
):
    """Run a tool and return its string result.

    The code runs in the isolated executor when one is configured, and in this
    process otherwise. Either way the arguments are validated here first, so an
    unknown tool or a bad argument never reaches it.

    sibyl passes the caller's bearer through on every tool call of a run, and the
    viewer sends its own on the plan-approval path. Before execution it is
    exchanged for a short role-free token carrying only this tool's scopes.

    `X-Agora-Document` names the live map the call is bound to, which is what a
    tool reading that map's sensor state answers about. A share link token binds
    nothing here: agora answers its asset routes to members.

    With `PLATFORM_JWT_SECRET` set the bearer must be a live platform token.
    Without the secret the route is open, which is the standalone dev flow.
    """
    token = bearer_token(authorization)
    # before the lookup, so an unauthenticated caller learns nothing from a 404
    require_platform_token(token)

    # schema-less modules are not in the manifest either, so they are unknown
    # here, and so is the approval route's own tool
    entry = next(
        (t for t in offered_tools() if t[0].__name__ == name and t[1]), None
    )
    if entry is None:
        raise HTTPException(status_code=404, detail=unknown_tool_detail(name))
    func, schema = entry

    try:
        args = schema(**request.args).model_dump(exclude_unset=True)
    except ValidationError as e:
        return {"result": f"❌ Invalid arguments: {e}"}

    try:
        with bound_document_scope(document_id_of(document)):
            # cloudfront drops a POST when the origin is silent for its response timeout
            result = execute_tool(
                name,
                func,
                args,
                token,
                Event() if request.notify else caller_disconnected,
            )
    except ToolRunRefused as e:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, str(e))
    except Exception as e:
        logger.exception(f"Tool {name} failed")
        result = f"❌ Tool execution failed: {e}"

    if request.notify:
        # the viewer parses the markers itself, and truncation would leave half a
        # JSON blob in the session, so the model gets the prose only
        prose = re.sub(r"\n?__[A-Z_]+__:.*", "", str(result))
        # this route is sync, so it runs in a worker thread with no event loop
        notify_error = asyncio.run(
            notify_agent(
                f"[{name} run from the viewer] {prose[:800]}",
                request.thread_id,
                authorization,
            )
        )
        if notify_error is not None:
            return {"result": result, "notify_error": notify_error}

    return {"result": result}


class ApprovalRequest(BaseModel):
    manifest_toml: str


# the module under src/agents/tools/ that records the click, dispatched by name
# the way every other tool is: the record has to land in the process that runs
# plan_workflow and run_workflow, which is the executor when one is configured
APPROVAL_TOOL = "approve_workflow"
# the one string that tool answers with when it recorded something
APPROVED_ATTRIBUTE = "APPROVED"


# sync for the same reason as the tool route: this dispatches a tool
@app.post("/workflow/approve", dependencies=[Depends(platform_auth)])
def approve_workflow(
    request: ApprovalRequest,
    caller_disconnected: Annotated[Event, Depends(caller_disconnected_event)],
    authorization: Annotated[str | None, Header()] = None,
):
    """Record that the person at the viewer approved a plan.

    The viewer's approve button posts this before it posts the run, and
    run_workflow refuses a manifest that has no approval. There is no tool route
    to the same record: a caller that could ask a tool for it never had to click.

    The bearer is the caller the approval is recorded for, so the plan, the
    approval and the run all have to be the same person.
    """
    token = bearer_token(authorization)

    entry = next(
        (t for t in load_external_tools() if t[0].__name__ == APPROVAL_TOOL), None
    )
    if entry is None:
        raise HTTPException(status_code=503, detail="the approval tool is not loaded")
    func, _ = entry

    try:
        result = execute_tool(
            APPROVAL_TOOL,
            func,
            {"manifest_toml": request.manifest_toml},
            token,
            caller_disconnected,
        )
    except ToolRunRefused as e:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, str(e))
    except Exception as e:
        logger.exception("Recording a plan approval failed")
        result = f"❌ Approval failed: {e}"

    # the tool's own success string, read off the module the loader returned so
    # this is not a second copy of it. Anything else is a refusal
    recorded = getattr(inspect.getmodule(func), APPROVED_ATTRIBUTE, None)
    return {"approved": result == recorded, "message": result}


def specs_to_draw(ui_specs: list[dict]) -> list[dict]:
    figures = []
    run_map = None
    for spec in ui_specs:
        if spec["type"] != "map":
            # models repeat a call they already made
            if spec not in figures:
                figures.append(spec)
            continue
        earlier = run_map or {"layers": []}
        layers = {layer["file"]: layer for layer in earlier["layers"] + spec["layers"]}
        run_map = {**earlier, **spec, "layers": list(layers.values())}
    return figures + ([run_map] if run_map else [])


async def agent_event_stream(
    message: str,
    user_token: str | None = None,
    thread_id: str | None = None,
    state=None,
):
    """Run a sibyl agent run and yield normalized (kind, payload) events.

    Single source of truth for the marker parsing. kinds:
    "text", "progress", "viewer_cmd", "ui_spec", "plan", "run", "error",
    "keepalive".
    /chat/agui renders these as AG-UI events.

    `user_token` is the caller's bearer. It names the session the run appends to
    and comes back on every tool call, so the tools act as this user. Without one
    sibyl refuses the run unless it was started with no gate.

    The bound document goes with it, so sibyl sends `X-Agora-Document` back on
    every tool call and a tool reading a live map answers about the one the
    asker is looking at.

    `state` is the viewer's AG-UI state: its own snapshot and the actions it can
    run. Both go into the system prompt, so the model answers about the map in
    front of the asker and can name an action back.
    """
    q: asyncio.Queue = asyncio.Queue()
    body = {**run_fields(state), "message": message}
    if user_token:
        body["user_token"] = user_token
    if thread_id:
        body["thread_id"] = thread_id
    document = current_bound_document()
    if document:
        body["document"] = document

    async def read_sibyl_stream():
        # no read timeout: a tool call can keep the stream silent for minutes
        timeout = httpx.Timeout(connect=10.0, read=None, write=30.0, pool=10.0)
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                async with client.stream(
                    "POST",
                    f"{SIBYL_URL}/runs",
                    json=body,
                ) as response:
                    response.raise_for_status()
                    async for line in response.aiter_lines():
                        if line.strip():
                            q.put_nowait(json.loads(line))
        except Exception as e:
            q.put_nowait({"__error__": str(e)})
        finally:
            q.put_nowait(None)

    sibyl_stream = asyncio.create_task(read_sibyl_stream())

    all_content = []
    assistant_texts = []
    ui_specs = []
    planned = False
    # RUN_ERROR is terminal for the client, so an aborted run still gets the
    # map its tools wrote before the error goes out
    run_error = None

    try:
        while True:
            try:
                event = await asyncio.wait_for(q.get(), timeout=15.0)
            except asyncio.TimeoutError:
                # Send keepalive comment to prevent browser SSE timeout
                yield ("keepalive", None)
                continue
            if event is None:
                break

            if "__error__" in event:
                run_error = event["__error__"]
                break

            kind = event.get("kind")

            if kind == "tool_call":
                tool_name = str(event.get("name", "") or "")
                tool_args = str(event.get("args", "") or "")
                logger.info(f"TOOL CALL: {tool_name}({tool_args[:200]})")
                yield ("progress", get_progress_text(tool_name, tool_args))
                continue

            if kind in ("text", "tool_return"):
                content = str(event.get("content", "") or "")
                tool_name = event.get("name") if kind == "tool_return" else None

                if kind == "tool_return":
                    logger.info(f"TOOL RETURN: {event.get('name')} {content[:300]}")
                    # Surface tool errors as progress events so the user sees them
                    if is_tool_failure(content):
                        yield ("progress", content[:200].split("\n")[0])
                else:
                    assistant_texts.append(content)

                if event.get("name") not in OUTPUT_LISTING_TOOLS:
                    all_content.append(content)

                # UI specs from the emit_ui_spec tool
                ui_specs.extend(marker_payloads(tool_name, content, UI_SPEC_MARKER))

                # Viewer commands from the viewer_control tool
                for command in marker_payloads(tool_name, content, VIEWER_COMMAND_MARKER):
                    yield ("viewer_cmd", command)

                # Workflow plan from plan_workflow, awaiting the user's approval
                for plan in marker_payloads(tool_name, content, PLAN_MARKER):
                    planned = True
                    yield ("plan", plan)

                # Per-step outcome of a run the model started itself, from run_workflow
                for report in marker_payloads(tool_name, content, RUN_MARKER):
                    yield ("run", report)

                if kind == "text":
                    yield ("text", content)
                continue

            if kind == "error":
                run_error = event.get("message", "")
                break

            if kind == "done":
                break
    except (asyncio.CancelledError, GeneratorExit):
        # sibyl aborts its run and the tool call in flight when this socket closes
        sibyl_stream.cancel()
        raise

    # a plan names output files that do not exist yet, and the inference below
    # cannot tell those from files a tool actually wrote
    if not ui_specs and not planned:
        # Primary: infer from full content, filter to files the agent mentioned
        with user_token_scope(user_token):
            inferred = infer_ui_spec_from_text(" ".join(all_content))
        if inferred and inferred.get("layers") and assistant_texts:
            agent_text = " ".join(assistant_texts)
            filtered = [
                layer
                for layer in inferred["layers"]
                if layer["file"] in agent_text
                or layer["file"].replace("outputs/", "") in agent_text
            ]
            inferred = {**inferred, "layers": filtered} if filtered else None
        if inferred:
            ui_specs.append(inferred)
    for spec in specs_to_draw(ui_specs):
        yield ("ui_spec", spec)
    if run_error is not None:
        yield ("error", run_error)


def render_agui_event(encoder: EventEncoder, kind: str, payload) -> str:
    """Render one normalized (kind, payload) event as AG-UI SSE frame(s)."""
    if kind == "keepalive":
        return ": keepalive\n\n"
    if kind == "text":
        # one message_id per assistant message: start, content, end
        message_id = str(uuid.uuid4())
        return (
            encoder.encode(
                TextMessageStartEvent(message_id=message_id, role="assistant")
            )
            + encoder.encode(
                TextMessageContentEvent(message_id=message_id, delta=payload)
            )
            + encoder.encode(TextMessageEndEvent(message_id=message_id))
        )
    if kind == "progress":
        return encoder.encode(
            CustomEvent(type=EventType.CUSTOM, name="progress", value={"text": payload})
        )
    if kind == "viewer_cmd":
        return encoder.encode(
            CustomEvent(type=EventType.CUSTOM, name="viewer_cmd", value=payload)
        )
    if kind == "ui_spec":
        return encoder.encode(
            CustomEvent(type=EventType.CUSTOM, name="ui_spec", value=payload)
        )
    if kind == "plan":
        return encoder.encode(
            CustomEvent(type=EventType.CUSTOM, name="plan", value=payload)
        )
    if kind == "run":
        return encoder.encode(
            CustomEvent(type=EventType.CUSTOM, name="run", value=payload)
        )
    if kind == "error":
        return encoder.encode(
            RunErrorEvent(type=EventType.RUN_ERROR, message=str(payload))
        )
    return ""


async def agui_stream(events, thread_id: str, run_id: str, accept: str | None = None):
    """Render a normalized (kind, payload) async stream as AG-UI SSE.

    RUN_STARTED first, RUN_FINISHED last (replaces the legacy done).
    """
    encoder = EventEncoder(accept=accept)
    yield encoder.encode(
        RunStartedEvent(type=EventType.RUN_STARTED, thread_id=thread_id, run_id=run_id)
    )
    # RUN_ERROR is terminal in AG-UI: nothing may follow it, so an errored run
    # must not fall through to RUN_FINISHED
    errored = False
    try:
        async for kind, payload in events:
            yield render_agui_event(encoder, kind, payload)
            if kind == "error":
                errored = True
                break
    except Exception as e:
        errored = True
        yield encoder.encode(RunErrorEvent(type=EventType.RUN_ERROR, message=str(e)))
    if not errored:
        yield encoder.encode(
            RunFinishedEvent(
                type=EventType.RUN_FINISHED, thread_id=thread_id, run_id=run_id
            )
        )


def token_subject(token: str | None) -> str | None:
    return str((platform_claims(token) or {}).get("sub") or "") or None


@app.post("/chat/agui", dependencies=[Depends(platform_auth)])
async def chat_agui(input: RunAgentInput, request: Request):
    """AG-UI event endpoint: the agent pipeline rendered as AG-UI SSE.

    The same bearer the gate checks is what sibyl holds for the run and sends
    back on every tool call, so the run acts as this caller. `X-Agora-Document`
    rides along the same way, naming the map the asker is looking at.

    `state` is the viewer's snapshot of itself and the actions it can run, and
    both reach the model as part of the run's system prompt.
    """
    user_messages = [m for m in input.messages if getattr(m, "role", None) == "user"]
    if not user_messages:
        raise HTTPException(status_code=400, detail="No user message in input")
    prompt = user_messages[-1].content or ""
    document = document_id_of(request.headers.get(DOCUMENT_HEADER))
    events = agent_event_stream(
        prompt,
        user_token=bearer_token(request.headers.get("authorization")),
        thread_id=input.thread_id,
        state=input.state,
    )

    async def bound_stream():
        # the binding has to hold while the stream runs: the run request is
        # built on the first pull, long after this route has returned
        with bound_document_scope(document):
            async for chunk in agui_stream(
                events,
                thread_id=input.thread_id,
                run_id=input.run_id,
                accept=request.headers.get("accept"),
            ):
                yield chunk

    return StreamingResponse(
        bound_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# ── serving a file by name, without leaving the tree ─────────────────
#
# the search dirs, the roots and the name variants all live in src.core.utils,
# so a tool argument is confined to exactly what a route may serve


@app.get("/outputs/{filename}", dependencies=[Depends(platform_auth)])
async def get_output(
    filename: str, authorization: Annotated[str | None, Header()] = None
):
    with user_token_scope(bearer_token(authorization)):
        outputs = caller_outputs_dir()
    path = resolve_under([filename], [outputs], [outputs])
    if not path:
        raise HTTPException(status_code=404, detail="File not found")
    return FileResponse(path)


@app.delete("/outputs/{filename}", dependencies=[Depends(platform_auth)])
async def delete_output(
    filename: str, authorization: Annotated[str | None, Header()] = None
):
    """Delete one file from the caller's own outputs directory.

    Same lookup as the GET on this path, so a delete reaches exactly the files
    that a get serves: a traversal, an absolute name and a symlink out of the
    tree all land outside the caller's directory and read as not found.
    """
    with user_token_scope(bearer_token(authorization)):
        outputs = caller_outputs_dir()
    path = resolve_under([filename], [outputs], [outputs])
    if not path or not os.path.isfile(path):
        raise HTTPException(status_code=404, detail="File not found")
    name = os.path.basename(path)
    try:
        os.remove(path)
    except OSError:
        logger.exception(f"could not delete output file {name}")
        raise HTTPException(status_code=500, detail="Could not delete the file")
    return {"deleted": name}


@app.get("/download/{filename}", dependencies=[Depends(platform_auth)])
async def download_file(
    filename: str, authorization: Annotated[str | None, Header()] = None
):
    """Download an output file as an attachment."""
    with user_token_scope(bearer_token(authorization)):
        outputs = caller_outputs_dir()
    path = resolve_under(
        name_candidates(os.path.basename(filename)), [outputs], [outputs]
    )
    if not path:
        raise HTTPException(status_code=404, detail="File not found")
    return FileResponse(
        path,
        filename=os.path.basename(path),
        media_type="application/octet-stream",
    )


# sync so FastAPI runs it in the threadpool: GDAL blocks for seconds on a large layer
@app.get("/geojson/{filename:path}", dependencies=[Depends(platform_auth)])
def get_geojson(
    filename: str, authorization: Annotated[str | None, Header()] = None
):
    """Convert a vector file (GPKG, SHP, GeoJSON) to GeoJSON for Leaflet."""
    try:
        with user_token_scope(bearer_token(authorization)):
            content = layer_geojson(filename)
    except HTTPException:
        raise
    except Exception:
        # the reader quotes the absolute path and the byte it choked on, so the
        # reason is logged rather than returned
        logger.exception(f"GeoJSON conversion failed for {filename}")
        raise HTTPException(status_code=500, detail="Failed to convert to GeoJSON")

    if content is None:
        raise HTTPException(status_code=404, detail=f"File not found: {filename}")
    return JSONResponse(content=content)


# reading live layer data stays open on purpose: a live document's members
# include share link guests who never sign in, and they cannot draw a layer they
# cannot fetch. The token in the url is the whole credential, so it is minted
# with 32 random bytes and names a file written once and never rewritten.
@app.get(f"/{LIVE_DATA_PATH}/{{token}}")
async def get_live_data(token: str):
    """Features published to a live document, by the token that names them."""
    if not LIVE_DATA_TOKEN_PATTERN.fullmatch(token):
        raise HTTPException(status_code=404, detail="Not found")
    path = resolve_under(
        [f"{token}{LAYER_DATA_SUFFIX}"], [str(LIVE_DATA_DIR)], [str(LIVE_DATA_DIR)]
    )
    if not path:
        raise HTTPException(status_code=404, detail="Not found")
    # a fetch is how a published file earns its keep, so the read is what dates
    # it. atime is not dependable enough to read this off, so it is set here.
    try:
        os.utime(path)
    except OSError:
        logger.warning("could not date a published layer on read")
    return FileResponse(path, media_type="application/geo+json")


@app.get("/datasets", dependencies=[Depends(platform_auth)])
async def get_datasets(authorization: Annotated[str | None, Header()] = None):
    with user_token_scope(bearer_token(authorization)):
        return load_catalogue()


UNUSABLE_UPLOAD_STEMS = ("", ".", "..")
UPLOAD_SUFFIXES = (".geojson", ".json", ".gpkg", ".zip", ".csv")
ZIPPED_LAYER_SUFFIXES = (".shp", ".gpkg")
LATITUDE_COLUMNS = ("lat", "latitude", "y")
LONGITUDE_COLUMNS = ("lon", "lng", "longitude", "x")
# longitudes past 180 are how a layer crosses the antimeridian in one piece
MAXIMUM_LONGITUDE = 360
MAXIMUM_LATITUDE = 90


def unzipped_layer(archive_path: Path, directory: Path) -> Path:
    with zipfile.ZipFile(archive_path) as archive:
        entries = [entry for entry in archive.infolist() if not entry.is_dir()]
        layer_names = [
            entry.filename
            for entry in entries
            if Path(entry.filename).suffix.lower() in ZIPPED_LAYER_SUFFIXES
            # macOS zips a ._ file beside every file
            and not Path(entry.filename).name.startswith("._")
        ]
        if not layer_names:
            raise HTTPException(400, "No supported file found in zip")
        if len(layer_names) > 1:
            raise HTTPException(
                400,
                f"The zip holds {len(layer_names)} layers: {', '.join(layer_names)}. "
                "Upload each one in a zip of its own.",
            )
        extracted = {entry.filename: archive.extract(entry, directory) for entry in entries}
    return Path(extracted[layer_names[0]])


def in_longitude_latitude(layer, filename: str):
    if layer.crs is None:
        placed = layer.set_crs("EPSG:4326")
    elif layer.crs.to_epsg() != 4326:
        placed = layer.to_crs("EPSG:4326")
    else:
        placed = layer
    west, south, east, north = (round(float(bound), 6) for bound in placed.total_bounds)
    if not (
        -MAXIMUM_LONGITUDE <= west <= east <= MAXIMUM_LONGITUDE
        and -MAXIMUM_LATITUDE <= south <= north <= MAXIMUM_LATITUDE
    ):
        raise HTTPException(
            400,
            f"'{filename}' names no coordinate reference system that fits its "
            f"coordinates. Its bounds are {west}, {south}, {east}, {north}, which are "
            "not longitude and latitude. Save it with its CRS (a shapefile needs its "
            ".prj file in the zip) or in EPSG:4326.",
        )
    return placed


def stored_path_of(source_field: str, source_name: str) -> Path | None:
    return next(
        (
            Path(EXEC_DIR) / entry["relative_path"]
            for entry in load_catalogue()
            if entry.get(source_field) == source_name
        ),
        None,
    )


def place_for_dataset(user_data: Path, name: str, replaced: Path | None) -> Path:
    stem, suffix = os.path.splitext(name)
    if replaced is not None and replaced.suffix == suffix:
        return replaced
    # a layer name is looked up in outputs before user_data
    outputs = Path(caller_outputs_dir())
    place, number = user_data / name, 2
    while (
        place.exists()
        or (outputs / place.name).exists()
        or place.name == CATALOGUE_NAME
    ):
        place = user_data / f"{stem}_{number}{suffix}"
        number += 1
    return place


def store_dataset(uploaded_path: Path, user_data: Path) -> dict:
    import geopandas as gpd
    import pandas as pd

    replaced = stored_path_of("uploaded_filename", uploaded_path.name)
    suffix = uploaded_path.suffix.lower()
    with tempfile.TemporaryDirectory(dir=uploaded_path.parent) as unzipped:
        layer_path = uploaded_path
        if suffix == ".zip":
            layer_path = unzipped_layer(uploaded_path, Path(unzipped))
        if suffix == ".csv":
            table = pd.read_csv(uploaded_path)
            latitude = next((c for c in table if c.lower() in LATITUDE_COLUMNS), None)
            longitude = next((c for c in table if c.lower() in LONGITUDE_COLUMNS), None)
            if latitude is None or longitude is None:
                stored_path = place_for_dataset(user_data, uploaded_path.name, replaced)
                uploaded_path.replace(stored_path)
                if replaced is not None and replaced != stored_path:
                    replaced.unlink()
                return {
                    "name": uploaded_path.stem,
                    "filename": stored_path.name,
                    "uploaded_filename": uploaded_path.name,
                    "relative_path": str(stored_path.relative_to(Path(EXEC_DIR))),
                    "geometry_type": "Table without coordinates",
                    "crs": None,
                    "columns": list(table.columns),
                    "bbox": None,
                    "row_count": len(table),
                    "uploaded_at": datetime.now().isoformat(),
                }
            layer = gpd.GeoDataFrame(
                table, geometry=gpd.points_from_xy(table[longitude], table[latitude])
            )
        else:
            layer = read_layer_file(layer_path)

        kept_as_uploaded = (
            suffix != ".csv"
            and layer_path.suffix.lower() != SHAPEFILE_SUFFIX
            and layer.crs is not None
            and layer.crs.to_epsg() == 4326
        )
        layer = in_longitude_latitude(layer, uploaded_path.name)
        if kept_as_uploaded:
            stored_path = place_for_dataset(
                user_data, f"{uploaded_path.stem}{layer_path.suffix}", replaced
            )
            layer_path.replace(stored_path)
        else:
            stored_path = place_for_dataset(
                user_data, f"{uploaded_path.stem}.gpkg", replaced
            )
            # GDAL rejects repeated values in a column that has the name of the FID column
            replace_geopackage(layer, stored_path, FID="feature_row")
    if replaced is not None and replaced != stored_path:
        replaced.unlink()

    geometry_types = layer.geometry.geom_type.dropna().value_counts()
    return {
        "name": layer_path.stem,
        "filename": stored_path.name,
        "uploaded_filename": uploaded_path.name,
        "relative_path": str(stored_path.relative_to(Path(EXEC_DIR))),
        "geometry_type": geometry_types.index[0] if len(geometry_types) else "Unknown",
        "crs": "EPSG:4326",
        "columns": [c for c in layer.columns if c != "geometry"],
        "bbox": list(map(float, layer.total_bounds)),
        "row_count": len(layer),
        "uploaded_at": datetime.now().isoformat(),
    }


def add_to_catalogue(dataset: dict) -> None:
    others = [
        entry
        for entry in load_catalogue()
        if entry["relative_path"] != dataset["relative_path"]
    ]
    save_catalogue([*others, dataset])


@app.post("/upload", dependencies=[Depends(platform_auth)])
async def upload_dataset(
    # not File(): that reads the whole body before the gate and the size limits run
    request: Request,
    authorization: Annotated[str | None, Header()] = None,
):
    user_token = bearer_token(authorization)
    # every path here is the caller's own: the directory, the catalogue
    with user_token_scope(user_token):
        user_data = caller_user_data_dir()
        async with upload_form(request, upload_limits) as form:
            file = form.get("file")
            thread_id = form.get("thread_id")
            if not isinstance(file, UploadFile) or isinstance(thread_id, UploadFile):
                raise HTTPException(400, "send one file in the 'file' field")
            # the multipart filename is the caller's to choose, directory part included
            try:
                raw_path = Path(
                    path_inside_directory("filename", user_data, file.filename or "")
                )
            except PathRefused as e:
                raise HTTPException(400, str(e))
            if raw_path.stem in UNUSABLE_UPLOAD_STEMS:
                raise HTTPException(
                    400,
                    f"the filename needs a name before its extension: '{raw_path.name}'",
                )
            suffix = raw_path.suffix.lower()
            if suffix not in UPLOAD_SUFFIXES:
                raise HTTPException(
                    status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                    f"'{raw_path.name}' is not a file type /upload reads. "
                    f"Send one of {', '.join(UPLOAD_SUFFIXES)}",
                )

            stored_bytes = checked_upload_bytes(file, upload_limits)
            if suffix == ".zip":
                stored_bytes = max(
                    stored_bytes,
                    checked_unzipped_bytes(file, raw_path.with_suffix(""), upload_limits),
                )
                await asyncio.to_thread(require_undamaged_zip, file)
            refusal = upload_budget.spend(token_subject(user_token), stored_bytes)
            if refusal is not None:
                raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, refusal)

            with tempfile.TemporaryDirectory(dir=user_data) as directory:
                uploaded_path = Path(directory) / raw_path.name
                await save_upload(file, uploaded_path)
                try:
                    # GDAL blocks for seconds on a large file
                    dataset = await asyncio.to_thread(
                        store_dataset, uploaded_path, Path(user_data)
                    )
                except HTTPException:
                    raise
                except Exception as e:
                    raise HTTPException(500, f"Could not read file: {e}")
        add_to_catalogue(dataset)

        # Notify the agent about the new dataset
        columns = dataset["columns"]
        col_preview = ", ".join(columns[:10]) + ("..." if len(columns) > 10 else "")
        notify_error = await notify_agent(
            f"[Dataset uploaded] '{dataset['name']}': {dataset['geometry_type']}, "
            f"{dataset['row_count']} rows, CRS: {dataset['crs']}, columns: {col_preview}. "
            f"Filename for tools: {dataset['filename']}",
            thread_id,
            authorization,
        )
        if notify_error is not None:
            return {**dataset, "notify_error": notify_error}

        return dataset


# sync for the same reason as the geojson route
@app.get("/stats/{filename:path}", dependencies=[Depends(platform_auth)])
def get_stats(
    filename: str, authorization: Annotated[str | None, Header()] = None
):
    """Return summary statistics for a vector layer."""

    with user_token_scope(bearer_token(authorization)):
        search_dirs = layer_search_dirs()
        roots = allowed_roots()

    path = resolve_under(name_candidates(filename), search_dirs, roots)

    if not path:
        raise HTTPException(status_code=404, detail=f"File not found: {filename}")

    try:
        gdf = read_layer_file(path)
        if gdf.crs and gdf.crs.to_epsg() != 4326:
            gdf = gdf.to_crs("EPSG:4326")

        count = int(len(gdf))
        geom_type = (
            gdf.geometry.geom_type.value_counts().index[0] if count else "Unknown"
        )

        # Area in km² for polygon layers
        area_km2 = None
        if "Polygon" in geom_type and gdf.crs:
            area_km2 = round(gdf.geometry.dropna().map(geodesic_area_km2).sum(), 2)

        # Pick the most informative categorical column
        PRIORITY_COLS = [
            "cuisine",
            "amenity",
            "shop",
            "building",
            "leisure",
            "landuse",
            "type",
            "highway",
            "natural",
            "tourism",
            "office",
            "public_transport",
            "mode",
        ]
        cat_col = None
        for col in PRIORITY_COLS:
            if col in gdf.columns:
                nuniq = gdf[col].nunique()
                if 2 <= nuniq <= 50:
                    cat_col = col
                    break
        if not cat_col:
            for col in gdf.select_dtypes(include="object").columns:
                if col in ("geometry", "name", "id"):
                    continue
                nuniq = gdf[col].nunique()
                if 2 <= nuniq <= 30:
                    cat_col = col
                    break

        breakdown = None
        if cat_col:
            # Exclude NaN and stringified nulls before counting
            series = gdf[cat_col].dropna()
            series = series[
                ~series.astype(str)
                .str.lower()
                .isin({"nan", "none", "null", "<na>", ""})
            ]
            vc = series.value_counts().head(8)
            if not vc.empty:
                breakdown = {
                    "column": cat_col,
                    "values": [
                        {"label": str(k), "count": int(v)} for k, v in vc.items()
                    ],
                }

        # Top numeric columns (skip lat/lon, ids)
        numeric_stats = []
        skip_numeric = {
            "lat",
            "lon",
            "latitude",
            "longitude",
            "x",
            "y",
            "id",
            "osm_id",
            "fid",
            "objectid",
        }
        for col in gdf.select_dtypes(include="number").columns[:4]:
            if col.lower() in skip_numeric:
                continue
            s = gdf[col].dropna()
            if len(s) == 0:
                continue
            numeric_stats.append(
                {
                    "column": col,
                    "min": round(float(s.min()), 2),
                    "max": round(float(s.max()), 2),
                    "mean": round(float(s.mean()), 2),
                }
            )

        return {
            "count": count,
            "geometry_type": geom_type,
            "area_km2": area_km2,
            "breakdown": breakdown,
            "numeric": numeric_stats[:3],
        }
    except Exception:
        logger.exception(f"Stats failed for {filename}")
        raise HTTPException(status_code=500, detail="Could not read the layer")


@app.get("/health")
async def health():
    return {"status": "ok"}


class DrawRequest(BaseModel):
    geojson: dict
    name: str = "drawn_area"
    # the sibyl session the note goes to. Without one there is no note at all
    thread_id: str | None = None


# a drawing is a few shapes placed by hand
DRAW_MAX_BODY_BYTES = BYTES_PER_MEGABYTE


def drawn_layer_and_geopackage(geojson: dict):
    import geopandas as gpd

    is_collection = geojson.get("type") == "FeatureCollection"
    features = geojson.get("features", [geojson]) if is_collection else [geojson]
    layer = gpd.GeoDataFrame.from_features(features, crs="EPSG:4326")
    if layer.empty:
        raise ValueError("No features in drawn GeoJSON")
    geopackage = io.BytesIO()
    layer.to_file(geopackage, driver="GPKG")
    return layer, geopackage


@app.post("/draw", dependencies=[Depends(platform_auth)])
async def save_drawn_area(
    request: Request, authorization: Annotated[str | None, Header()] = None
):
    """Save a GeoJSON feature drawn on the map to a GPKG in the caller's user_data."""
    body = await bounded_request(request, DRAW_MAX_BODY_BYTES).body()
    try:
        drawing = DrawRequest.model_validate_json(body)
    except ValidationError as e:
        raise RequestValidationError(e.errors())
    user_token = bearer_token(authorization)
    # every path here is the caller's own: the directory, the catalogue
    with user_token_scope(user_token):
        user_data = Path(caller_user_data_dir())

        drawing_name = drawing.name.strip()
        safe_name = re.sub(r"[^\w]", "_", drawing_name)[:30] or "drawn_area"

        try:
            gdf, gpkg = await asyncio.to_thread(drawn_layer_and_geopackage, drawing.geojson)
        except Exception as e:
            raise HTTPException(status_code=400, detail=f"Could not save drawn area: {e}")

        refusal = upload_budget.spend(token_subject(user_token), gpkg.getbuffer().nbytes)
        if refusal is not None:
            raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, refusal)
        gpkg_path = place_for_dataset(
            user_data,
            f"{safe_name}.gpkg",
            stored_path_of("drawing_name", drawing_name),
        )
        with tempfile.TemporaryDirectory(dir=user_data) as directory:
            unfinished = Path(directory) / gpkg_path.name
            unfinished.write_bytes(gpkg.getvalue())
            unfinished.replace(gpkg_path)

        relative_path = str(gpkg_path.relative_to(Path(EXEC_DIR)))
        geom_types = gdf.geometry.geom_type.dropna().value_counts()
        metadata = {
            "name": safe_name,
            "filename": gpkg_path.name,
            "drawing_name": drawing_name,
            "relative_path": relative_path,
            "geometry_type": geom_types.index[0] if len(geom_types) else "Unknown",
            "crs": "EPSG:4326",
            "columns": [],
            "bbox": list(map(float, gdf.total_bounds)),
            "row_count": int(len(gdf)),
            "uploaded_at": datetime.now().isoformat(),
        }

        add_to_catalogue(metadata)

        # Notify the agent about the drawn area
        bounds = gdf.total_bounds
        center_lon = round(float((bounds[0] + bounds[2]) / 2), 4)
        center_lat = round(float((bounds[1] + bounds[3]) / 2), 4)
        notify_error = await notify_agent(
            f"[User drew a shape on the map] '{safe_name}': {metadata['geometry_type']}, "
            f"center lon={center_lon}, lat={center_lat}. "
            f"Filename for tools: {gpkg_path.name}",
            drawing.thread_id,
            authorization,
        )
        if notify_error is not None:
            return {**metadata, "notify_error": notify_error}

        return metadata


class ExportPDFRequest(BaseModel):
    title: str = "GeoLang Analysis Report"
    summary: str = ""
    layers: list = []
    center: list = [20, 0]
    zoom: int = 10
    basemap: str = "osm"
    width: int = Field(1280, ge=1, le=MAXIMUM_EXPORT_SIDE_PIXELS)
    height: int = Field(900, ge=1, le=MAXIMUM_EXPORT_SIDE_PIXELS)


@app.post("/export-pdf", dependencies=[Depends(platform_auth)])
async def export_pdf(
    request: ExportPDFRequest, authorization: Annotated[str | None, Header()] = None
):
    """Generate a PDF report using a Playwright headless screenshot (captures real tile imagery)."""
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    pdf_filename = f"report_{timestamp}.pdf"
    with user_token_scope(bearer_token(authorization)):
        caller = current_caller_directory()
        pdf_path = os.path.join(caller_outputs_dir(), pdf_filename)

    base_url = os.environ.get("APP_BASE_URL", "http://localhost:8080")
    layer_param = ",".join(os.path.basename(f) for f in request.layers)
    lat, lon = request.center[0], request.center[1]
    url = (
        f"{base_url}/?screenshot=1"
        f"&lat={lat}&lon={lon}&zoom={request.zoom}"
        f"&basemap={request.basemap}"
        f"&title={quote(request.title)}"
        f"&summary={quote(request.summary)}"
        + (f"&layers={layer_param}" if layer_param else "")
    )

    async def write_pdf(page):
        await page.pdf(
            path=pdf_path,
            width=f"{request.width}px",
            height=f"{request.height}px",
            print_background=True,
        )

    await run_map_export("PDF", caller, url, request.width, request.height, write_pdf)
    return {"pdf_filename": pdf_filename, "download_url": f"/download/{pdf_filename}"}


class ExportPNGRequest(BaseModel):
    center: list = [20, 0]
    zoom: int = 10
    layers: list = []
    width: int = Field(1280, ge=1, le=MAXIMUM_EXPORT_SIDE_PIXELS)
    height: int = Field(800, ge=1, le=MAXIMUM_EXPORT_SIDE_PIXELS)
    basemap: str = "osm"


@app.post("/export-png", dependencies=[Depends(platform_auth)])
async def export_png(
    request: ExportPNGRequest, authorization: Annotated[str | None, Header()] = None
):
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    png_filename = f"map_{timestamp}.png"
    with user_token_scope(bearer_token(authorization)):
        caller = current_caller_directory()
        png_path = os.path.join(caller_outputs_dir(), png_filename)

    base_url = os.environ.get("APP_BASE_URL", "http://localhost:8080")
    layer_param = ",".join(os.path.basename(f) for f in request.layers)
    lat, lon = request.center[0], request.center[1]
    url = (
        f"{base_url}/?screenshot=1"
        f"&lat={lat}&lon={lon}&zoom={request.zoom}"
        f"&basemap={request.basemap}"
        + (f"&layers={layer_param}" if layer_param else "")
    )

    async def write_png(page):
        map_el = await page.query_selector("#map")
        if map_el:
            await map_el.screenshot(path=png_path)
        else:
            await page.screenshot(path=png_path, full_page=False)

    await run_map_export("PNG", caller, url, request.width, request.height, write_png)
    return {"png_filename": png_filename, "download_url": f"/download/{png_filename}"}


# ── Session management (proxied to sibyl) ────────────────────────────


class RenameSessionRequest(BaseModel):
    name: str


class SwitchSessionRequest(BaseModel):
    session_id: str


@app.get("/sessions", dependencies=[Depends(platform_auth)])
async def list_sessions(authorization: Annotated[str | None, Header()] = None):
    response = await sibyl_request("GET", "/sessions", authorization)
    return response.json()


@app.post("/sessions/new", dependencies=[Depends(platform_auth)])
async def create_session(authorization: Annotated[str | None, Header()] = None):
    """Create a new session and make it the caller's active one."""
    existing = (await sibyl_request("GET", "/sessions", authorization)).json()
    name = f"Session {len(existing) + 1}"
    created = (
        await sibyl_request(
            "POST", "/sessions", authorization, json={"name": name}
        )
    ).json()
    return {"id": created["id"], "name": created["name"]}


@app.post("/sessions/switch", dependencies=[Depends(platform_auth)])
async def switch_session(
    request: SwitchSessionRequest,
    authorization: Annotated[str | None, Header()] = None,
):
    """Switch to an existing session of the caller's own."""
    response = await sibyl_request(
        "POST", f"/sessions/{request.session_id}/activate", authorization
    )
    if response.status_code == 404:
        raise HTTPException(status_code=404, detail="Session not found")
    return response.json()


@app.put("/sessions/{session_id}/rename", dependencies=[Depends(platform_auth)])
async def rename_session(
    session_id: str,
    request: RenameSessionRequest,
    authorization: Annotated[str | None, Header()] = None,
):
    response = await sibyl_request(
        "PATCH",
        f"/sessions/{session_id}",
        authorization,
        json={"name": request.name},
    )
    if response.status_code == 404:
        raise HTTPException(status_code=404, detail="Session not found")
    return {"id": session_id, "name": request.name}


@app.delete("/sessions/{session_id}", dependencies=[Depends(platform_auth)])
async def delete_session(
    session_id: str, authorization: Annotated[str | None, Header()] = None
):
    response = await sibyl_request(
        "DELETE", f"/sessions/{session_id}", authorization
    )
    if response.status_code == 400:
        raise HTTPException(
            status_code=400,
            detail="Cannot delete the active session. Switch to another first.",
        )
    if response.status_code == 404:
        raise HTTPException(status_code=404, detail="Session not found")
    return response.json()


# ── Model selection (proxied to sibyl) ───────────────────────────────


def _sibyl_passthrough(response: httpx.Response) -> Response:
    """Hand sibyl's status and body back untouched."""
    return Response(
        content=response.content,
        status_code=response.status_code,
        media_type=response.headers.get("content-type"),
    )


@app.get("/models", dependencies=[Depends(platform_auth)])
async def list_models(request: Request):
    """Sibyl's model profiles and which one is active for the caller."""
    return _sibyl_passthrough(
        await sibyl_request("GET", "/models", request.headers.get("authorization"))
    )


@app.put("/model", dependencies=[Depends(platform_auth)])
async def set_model(request: Request):
    """Switch the caller's model. 404 unknown profile, 409 not available."""
    return _sibyl_passthrough(
        await sibyl_request(
            "PUT",
            "/model",
            request.headers.get("authorization"),
            json=await request.json(),
        )
    )


@app.put("/model/default", dependencies=[Depends(platform_auth)])
async def set_default_model(request: Request):
    return _sibyl_passthrough(
        await sibyl_request(
            "PUT",
            "/model/default",
            request.headers.get("authorization"),
            json=await request.json(),
        )
    )


@app.put("/model/cloud", dependencies=[Depends(platform_auth)])
async def set_cloud_model(request: Request):
    """Rewrite sibyl's default `cloud` provider. Key is write-only."""
    return _sibyl_passthrough(
        await sibyl_request(
            "PUT",
            "/model/cloud",
            request.headers.get("authorization"),
            json=await request.json(),
        )
    )


@app.put("/model/providers", dependencies=[Depends(platform_auth)])
async def upsert_model_provider(request: Request):
    """Add or update a named cloud or local provider. Key is write-only."""
    return _sibyl_passthrough(
        await sibyl_request(
            "PUT",
            "/model/providers",
            request.headers.get("authorization"),
            json=await request.json(),
        )
    )


@app.delete("/model/providers/{provider_id}", dependencies=[Depends(platform_auth)])
async def delete_model_provider(provider_id: str, request: Request):
    """Remove a named provider and its profiles."""
    return _sibyl_passthrough(
        await sibyl_request(
            "DELETE",
            f"/model/providers/{provider_id}",
            request.headers.get("authorization"),
        )
    )


@app.get("/debug/tools")
def debug_tools():
    """Names of the tools geolang serves to sibyl."""
    return {"tools": [func.__name__ for func, _ in offered_tools()]}


class ShareRequest(BaseModel):
    title: str = "GeoLang Analysis"
    summary: str = ""
    layers: list = []
    center: list = []
    zoom: int = 12


# a share is a title, a summary and layer names
SHARE_MAX_BODY_BYTES = BYTES_PER_MEGABYTE


@app.post("/share", dependencies=[Depends(platform_auth)])
async def create_share(request: Request):
    """Create a shareable snapshot of the current map state."""
    body = await bounded_request(request, SHARE_MAX_BODY_BYTES).body()
    try:
        share = ShareRequest.model_validate_json(body)
    except ValidationError as e:
        raise RequestValidationError(e.errors())
    # reading a share needs no token, so the id is the credential and has to be
    # long enough that guessing one is hopeless
    share_id = secrets.token_urlsafe(16)
    save_share(
        share_id,
        {
            "title": share.title,
            "summary": share.summary,
            "layers": share.layers,
            "center": share.center,
            "zoom": share.zoom,
            "created_at": datetime.now().isoformat(),
        },
    )
    return {"share_id": share_id, "url": f"/share/{share_id}"}


# reading a share stays open on purpose: a share link is meant for someone who
# never signs in, and the id is the only thing standing in for a credential. The
# layers it names are still behind the gate, so a signed-out consumer gets the
# view and the summary, not the data.
@app.get("/share/{share_id}/data")
async def get_share_data(share_id: str):
    """Return share metadata as JSON (for the client to reconstruct the view)."""
    share = load_share(share_id)
    if share is None:
        raise HTTPException(status_code=404, detail="Share not found")
    return share


@app.get("/share/{share_id}")
async def view_share(share_id: str):
    """Serve the app so the client JS can load the share by reading the URL path."""
    if load_share(share_id) is None:
        raise HTTPException(status_code=404, detail="Share not found")
    static_dir = Path(__file__).parent.parent / "static"
    return FileResponse(str(static_dir / "index.html"))


@app.get("/")
async def index():
    static_dir = Path(__file__).parent.parent / "static"
    return FileResponse(str(static_dir / "index.html"))


# Mount static assets (JS, CSS, etc.)
static_dir = Path(__file__).parent.parent / "static"
if static_dir.exists():
    app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

"""Where a tool call runs: in this process, or in the isolated executor.

A tool hands caller-written arguments to geopandas and GDAL, so a
process that runs one can be made to run other things. This process holds the
platform signing secret, which is worth every user's identity on every service
in the platform. With `GEOLANG_EXECUTOR_URL` set the call is forwarded to a
process that holds no signing secret, no service account and no model key. The
only platform token it sees is a five-minute token limited to that tool's exact
downstream operation scopes.

Unset, tools run here. That is the standalone stack, the test suite and a
single-tenant self-host, where there is no second tenant for an escape to reach.
Nothing in the process can tell a single-tenant deployment from a multi-tenant
one, so this is a deployment's choice rather than something checked here.

The forwarded call also carries which outputs directory the files belong in.
Only this side holds the secret that turns a bearer into a subject, so the
executor would otherwise have to write every caller's files to one directory.
"""

from __future__ import annotations

import asyncio
import logging
import os
import threading
from collections.abc import AsyncIterator

import httpx
from fastapi import Request

from src.api.tool_run_limits import ToolRunLimits
from src.core.auth import exchange_tool_token, platform_secret, source_token_role
from src.core.bound_document import current_bound_document
from src.core.user_token import user_token_scope
from src.core.utils import current_caller_directory

logger = logging.getLogger(__name__)

EXECUTOR_URL_ENV = "GEOLANG_EXECUTOR_URL"
EXECUTOR_SECRET_ENV = "GEOLANG_EXECUTOR_SECRET"
# says the caller is the API rather than anything else that reached the port
EXECUTOR_SECRET_HEADER = "X-Geolang-Executor"
# over the longest wait for a turn, worker start and tool timeout added together
EXECUTOR_TIMEOUT_SECONDS = 1100.0
# anyio's default of 40 runs out when that many calls wait for a turn
TOOL_CALL_THREADS = 200

PTOLEMY_READ_SCOPE = "ptolemy:read"
TILETOPIA_READ_SCOPE = "tiletopia:read"
TILETOPIA_RASTER_OPS_SCOPE = "tiletopia:raster-ops"
GEODUKT_RUN_SCOPE = "geodukt:run"
AGORA_READ_SCOPE = "agora:read"
AGORA_WRITE_SCOPE = "agora:write"

ADMIN_ROLE = "admin"
EDITOR_ROLE = "editor"
VIEWER_ROLE = "viewer"
ALL_PLATFORM_ROLES = frozenset({ADMIN_ROLE, EDITOR_ROLE, VIEWER_ROLE})
WRITE_PLATFORM_ROLES = frozenset({ADMIN_ROLE, EDITOR_ROLE})

SCOPE_SOURCE_ROLES = {
    PTOLEMY_READ_SCOPE: ALL_PLATFORM_ROLES,
    TILETOPIA_READ_SCOPE: ALL_PLATFORM_ROLES,
    TILETOPIA_RASTER_OPS_SCOPE: WRITE_PLATFORM_ROLES,
    GEODUKT_RUN_SCOPE: WRITE_PLATFORM_ROLES,
    AGORA_READ_SCOPE: ALL_PLATFORM_ROLES,
    AGORA_WRITE_SCOPE: ALL_PLATFORM_ROLES,
}

TOOL_SCOPES = {
    "ptolemy_query": (PTOLEMY_READ_SCOPE,),
    "query_network": (PTOLEMY_READ_SCOPE,),
    "list_tilesets": (TILETOPIA_READ_SCOPE,),
    "query_elements": (TILETOPIA_READ_SCOPE,),
    "raster_op": (TILETOPIA_READ_SCOPE, TILETOPIA_RASTER_OPS_SCOPE),
    "raster_values": (TILETOPIA_READ_SCOPE,),
    "satellite_images": (TILETOPIA_READ_SCOPE, TILETOPIA_RASTER_OPS_SCOPE),
    "run_workflow": (GEODUKT_RUN_SCOPE,),
    "spatial_autocorrelation": (GEODUKT_RUN_SCOPE,),
    "regression": (GEODUKT_RUN_SCOPE,),
    "asset_readings": (AGORA_READ_SCOPE,),
}

API_PROCESS_TOOLS = frozenset(
    {
        # agora's security group on AWS admits the API process and not the executor
        "asset_readings",
        # raster_op and satellite_images wait up to three minutes for tiletopia, and the executor has two worker slots
        "raster_op",
        "satellite_images",
    }
)


def executor_url() -> str | None:
    """Where the isolated executor answers, or None when tools run here."""
    return (os.environ.get(EXECUTOR_URL_ENV) or "").strip().rstrip("/") or None


def executor_secret() -> str | None:
    """The shared value the executor checks its callers against."""
    return (os.environ.get(EXECUTOR_SECRET_ENV) or "").strip() or None


def required_tool_scopes(name: str) -> tuple[str, ...]:
    """The downstream operations one named tool execution may perform."""
    return TOOL_SCOPES.get(name, ())


def source_role_allows_scopes(role: str | None, scopes: tuple[str, ...]) -> bool:
    """Whether delegated operations stay within the source token's role."""
    return all(role in SCOPE_SOURCE_ROLES.get(scope, frozenset()) for scope in scopes)


def downstream_token(
    source_token: str | None, scopes: list[str] | tuple[str, ...]
) -> str | None:
    """A reduced bearer for exact operations, or the dev bearer unchanged."""
    if platform_secret() is None:
        return source_token
    requested_scopes = tuple(scopes)
    role = source_token_role(source_token)
    if not source_role_allows_scopes(role, requested_scopes):
        shown_role = role or "unknown"
        allowed_roles = frozenset.intersection(
            *(SCOPE_SOURCE_ROLES[scope] for scope in requested_scopes)
        )
        raise PermissionError(
            f"this needs the {' or '.join(sorted(allowed_roles))} role, and the user has "
            f"the {shown_role} role. Tell the user that an admin can change it"
        )
    token = exchange_tool_token(source_token, requested_scopes)
    if token is None:
        raise RuntimeError("could not mint a scoped token for this operation")
    return token


def tool_execution_token(name: str, source_token: str | None) -> str | None:
    """The bearer a named tool receives for one execution."""
    return downstream_token(source_token, required_tool_scopes(name))


tool_runs = ToolRunLimits.from_environment()


async def caller_disconnected_event(
    request: Request,
) -> AsyncIterator[threading.Event]:
    caller_disconnected = threading.Event()

    async def set_on_disconnect() -> None:
        # uvicorn answers receive with http.disconnect once the socket closes
        try:
            while (await request.receive())["type"] != "http.disconnect":
                pass
        finally:
            # anyio keeps a cancelled request waiting for its thread, so this is the only signal at shutdown
            caller_disconnected.set()

    watcher = asyncio.create_task(set_on_disconnect())
    try:
        yield caller_disconnected
    finally:
        # uvicorn cancels running requests at its graceful shutdown timeout
        caller_disconnected.set()
        watcher.cancel()


def execute_tool(
    name: str,
    func,
    args: dict,
    token: str | None,
    caller_disconnected: threading.Event,
) -> str:
    """Run one already-validated tool call and answer with its result.

    Raises ToolRunRefused past the caller's tool run limits, and otherwise what
    the tool raised, so both callers report a failure the way they always have.
    """
    token = tool_execution_token(name, token)
    url = executor_url()
    with tool_runs.run(token):
        if url is None or name in API_PROCESS_TOOLS:
            with user_token_scope(token):
                return str(func(**args))
        return _execute_remotely(url, name, args, token, caller_disconnected)


CALLER_DISCONNECT_POLL_SECONDS = 0.05


async def _post_until_caller_disconnects(
    url: str, body: dict, headers: dict, caller_disconnected: threading.Event
) -> httpx.Response:
    async with httpx.AsyncClient(timeout=EXECUTOR_TIMEOUT_SECONDS) as client:
        post = asyncio.create_task(client.post(url, json=body, headers=headers))
        while not caller_disconnected.is_set():
            finished, _ = await asyncio.wait(
                {post}, timeout=CALLER_DISCONNECT_POLL_SECONDS
            )
            if finished:
                return post.result()
        # httpcore closes the connection of a cancelled request
        post.cancel()
        await asyncio.wait({post})
    raise RuntimeError("the caller disconnected before the tool finished")


def _execute_remotely(
    url: str,
    name: str,
    args: dict,
    token: str | None,
    caller_disconnected: threading.Event,
) -> str:
    headers = {}
    secret = executor_secret()
    if secret:
        headers[EXECUTOR_SECRET_HEADER] = secret
    if token:
        headers["Authorization"] = f"Bearer {token}"

    with user_token_scope(token):
        outputs_directory = current_caller_directory()

    try:
        response = asyncio.run(
            _post_until_caller_disconnects(
                f"{url}/run/{name}",
                # own fields, not args: args are the caller's to write
                {
                    "args": args,
                    "outputs_directory": outputs_directory,
                    "document_id": current_bound_document(),
                },
                headers,
                caller_disconnected,
            )
        )
    except httpx.HTTPError as e:
        raise RuntimeError(f"the tool executor is unreachable: {e}") from e

    if response.status_code != 200:
        raise RuntimeError(
            f"the tool executor refused the call with {response.status_code}"
        )

    body = response.json()
    if "error" in body:
        # the traceback stayed in the executor's log, where the code that raised
        # it also lives
        raise RuntimeError(str(body["error"]))
    return str(body["result"])


def report_configuration() -> None:
    """Log where tool code will run, and what that costs when it is here.

    A missing executor is not refused. Running tools in this process is a
    legitimate deployment, and a refusal would take out every gated self-host
    that has exactly one tenant.
    """
    from src.core.auth import SECRET_ENV, platform_secret

    url = executor_url()
    if url is None:
        if platform_secret() is None:
            logger.info("tools run in this process")
            return
        logger.warning(
            f"tools run in this process, which holds {SECRET_ENV}. A tool that "
            f"escapes its arguments can read that secret and sign a token for "
            f"any user on any service. Set {EXECUTOR_URL_ENV} before serving "
            "more than one tenant."
        )
        return

    if executor_secret() is None:
        logger.warning(
            f"{EXECUTOR_URL_ENV} is set but {EXECUTOR_SECRET_ENV} is not, so "
            "the executor will refuse every call."
        )
    logger.info(f"tools run in the executor at {url}")

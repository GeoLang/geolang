"""The process that runs tool code, and holds nothing worth stealing.

A tool hands caller-written arguments to geopandas and QGIS, so this
process is treated as one an attacker may end up inside. It is given no platform
signing secret, no service account token and no model API key. The only
platform token it sees is a five-minute role-free bearer with the exact downstream
operation scopes that call's tool needs. It is never written down.

`GEOLANG_EXECUTOR_SECRET` says the caller is the API. Whoever is inside here
already knows that value, which is the point: it keeps anything else that can
reach the port from running tools, and claims nothing about the process itself.

Arguments are validated again here rather than trusted from the API. This is a
network endpoint, and the schema is the only thing standing between a request
body and a tool's parameters.

The call names the outputs directory its files belong in, because verifying a
subject needs the signing secret this process is deliberately not given. The
name is checked here anyway, and a name that fails is refused: writing to the
shared parent instead is the leak this exists to close.
"""

from __future__ import annotations

import logging
import secrets
from contextlib import asynccontextmanager
from threading import Event
from typing import Annotated

import anyio.to_thread
from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel, ValidationError

from src.agents.agent_manager import load_external_tools, needs_no_worker
from src.api.tool_worker_pool import ToolRun, execute, tool_workers
from src.core.tool_executor import (
    EXECUTOR_SECRET_ENV,
    TOOL_CALL_THREADS,
    caller_disconnected_event,
    executor_secret,
)
from src.core.user_token import bearer_token
from src.core.utils import valid_caller_directory_name

logging.basicConfig(level=logging.INFO)


def require_configuration() -> None:
    """Refuse to start with no shared secret, so nothing reachable can run tools."""
    if executor_secret() is None:
        raise RuntimeError(
            f"{EXECUTOR_SECRET_ENV} is not set. Generate a random value and give "
            "it to this process and to the API, so nothing else that reaches "
            "this port can run tools here."
        )


def executor_auth(
    x_geolang_executor: Annotated[str | None, Header()] = None,
) -> None:
    presented = (x_geolang_executor or "").strip()
    expected = executor_secret() or ""
    if not presented or not secrets.compare_digest(presented, expected):
        raise HTTPException(status_code=401, detail="missing or wrong executor secret")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    anyio.to_thread.current_default_thread_limiter().total_tokens = TOOL_CALL_THREADS
    load_external_tools()
    tool_workers.start()
    yield
    tool_workers.shutdown()


require_configuration()

app = FastAPI(title="GeoLang tool executor", lifespan=lifespan)


class ToolCallRequest(BaseModel):
    args: dict = {}
    outputs_directory: str | None = None
    # the live map the call is bound to, for a tool that reads it
    document_id: str | None = None


# sync so FastAPI runs it in the threadpool: tools block for minutes
@app.post("/run/{name}", dependencies=[Depends(executor_auth)])
def run_tool(
    name: str,
    request: ToolCallRequest,
    caller_disconnected: Annotated[Event, Depends(caller_disconnected_event)],
    authorization: Annotated[str | None, Header()] = None,
):
    """Execute one tool as the holder of the bearer, and answer with its result."""
    directory = request.outputs_directory
    if directory is not None and not valid_caller_directory_name(directory):
        raise HTTPException(status_code=400, detail="malformed outputs directory")

    entry = next(
        (t for t in load_external_tools() if t[0].__name__ == name and t[1]), None
    )
    if entry is None:
        raise HTTPException(status_code=404, detail=f"Unknown tool: {name}")
    func, schema = entry

    try:
        args = schema(**request.args).model_dump(exclude_unset=True)
    except ValidationError as e:
        return {"error": f"Invalid arguments: {e}"}

    tool_run = ToolRun(
        name=name,
        module=func.__module__,
        qualified_name=func.__qualname__,
        args=args,
        token=bearer_token(authorization),
        outputs_directory=directory,
        document_id=request.document_id,
    )
    if needs_no_worker(func):
        return execute(tool_run)
    return tool_workers.run(tool_run, caller_disconnected)


@app.get("/health")
async def health():
    return {"status": "ok"}

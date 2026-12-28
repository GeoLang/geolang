"""Markers a tool writes into its text output for the client to act on.

A tool returns one string. Anything the client has to do rather than read
travels as a ``MARKER:{json}`` line inside it, so the same result serves a
transcript, the AG-UI stream and the live document bridge.
"""

from __future__ import annotations

import json
import logging

logger = logging.getLogger(__name__)

UI_SPEC_MARKER = "__UI_SPEC__:"
VIEWER_COMMAND_MARKER = "__VIEWER_CMD__:"
PLAN_MARKER = "__PLAN__:"
RUN_MARKER = "__RUN__:"

TOOLS_BY_MARKER = {
    UI_SPEC_MARKER: {"emit_ui_spec"},
    VIEWER_COMMAND_MARKER: {"viewer_control", "sql_query", "raster_op", "satellite_images"},
    PLAN_MARKER: {"plan_workflow"},
    RUN_MARKER: {"run_workflow"},
}


def marker_payloads(tool_name: str | None, content: str, marker: str):
    # other tools print names and attributes from a user's files, and those can contain a marker line
    if tool_name not in TOOLS_BY_MARKER[marker]:
        return
    for part in content.split(marker)[1:]:
        line = part.split("\n")[0].strip()
        try:
            payload = json.loads(line)
        except ValueError:
            logger.warning(f"unparseable {marker} payload: {line[:120]}")
            continue
        yield payload

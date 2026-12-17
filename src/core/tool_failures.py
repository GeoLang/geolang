# the prefixes a tool puts in front of a failure it reports without raising
TOOL_FAILURE_PREFIXES = ("❌", "ERROR")


def is_tool_failure(result: str) -> bool:
    return result.startswith(TOOL_FAILURE_PREFIXES)

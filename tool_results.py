"""Shared interpretation of the legacy string-based tool result contract."""

import json
import re


def normalize_mcp_result(result, tool_name: str) -> str:
    """Preserve protocol errors across MCP SDK 1/2 attribute naming."""
    content = result.content
    if isinstance(content, str):
        output = content
    elif isinstance(content, list):
        output = "\n".join(str(getattr(item, "text", item)) for item in content)
    else:
        output = str(content) if content is not None else ""
    if getattr(result, "isError", False) is True or getattr(result, "is_error", False) is True:
        return f"Error: MCP tool {tool_name} failed: {output or 'No error detail provided.'}"
    structured = getattr(result, "structuredContent", None) or getattr(result, "structured_content", None)
    if not output and isinstance(structured, dict):
        output = json.dumps(structured)
    return output or "Error: MCP tool returned no usable result; completion could not be verified."


def result_is_error(result: str) -> bool:
    text = result.strip()
    if not text:
        return True  # No result is not evidence of success.
    if re.match(
        r"^(?:error\b|tool execution error:|mcp execution error:|"
        r"[\w.]+(?:Error|Exception):|action denied\b|\[HITL_PENDING\])",
        text,
        re.IGNORECASE,
    ):
        return True
    try:
        payload = json.loads(text)
    except (ValueError, TypeError):
        return False
    return isinstance(payload, dict) and (
        payload.get("isError") is True
        or payload.get("success") is False
        or payload.get("status") in ("error", "failed", "failure")
        or bool(payload.get("error"))
    )

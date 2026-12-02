import json
import re
from typing import List

from tools.base import audit_log
from tools.registry import register_tool


def _collect_all_tool_schemas() -> List[dict]:
    """Gather all built-in and dynamically connected MCP tool schemas."""
    from tools import TOOLS_SCHEMAS
    from tools.mcp_manager import mcp_manager

    combined: dict[str, dict] = {}
    for item in TOOLS_SCHEMAS:
        fn = item.get("function") if isinstance(item, dict) else None
        if isinstance(fn, dict) and fn.get("name"):
            combined[fn["name"]] = fn

    for item in getattr(mcp_manager, "tool_schemas", []) or []:
        fn = item.get("function") if isinstance(item, dict) else None
        if isinstance(fn, dict) and fn.get("name"):
            combined[fn["name"]] = fn

    return list(combined.values())


@register_tool()
def tool_search(query: str, max_results: int = 5) -> str:
    """Search and retrieve full JSON parameter schemas for available tools.

    Query modes:
      - `select:tool_a,tool_b`: Directly fetch exact tools by name.
      - `+required_term optional_terms`: Filter tools whose name/description contains required_term, ranked by optional_terms.
      - `keyword1 keyword2`: Rank tools by keyword matches across tool names, descriptions, and argument properties.
    """
    if not isinstance(query, str) or not query.strip():
        err = "Error: `query` must be a non-empty string."
        audit_log("tool_search", {"query": query}, "error", err)
        return err

    if not isinstance(max_results, int) or max_results < 1:
        max_results = 5
    max_results = min(max_results, 50)

    clean_query = query.strip()
    all_schemas = _collect_all_tool_schemas()
    by_name = {schema["name"].lower(): schema for schema in all_schemas}

    matched: List[dict] = []

    if clean_query.lower().startswith("select:"):
        raw_names = clean_query[len("select:") :].split(",")
        for raw in raw_names:
            candidate = raw.strip().lower()
            if not candidate:
                continue
            if candidate in by_name:
                matched.append(by_name[candidate])
            else:
                # Also check without mcp__<server>__ prefix
                for name_lower, schema in by_name.items():
                    if name_lower.endswith(f"__{candidate}"):
                        matched.append(schema)
                        break
    else:
        tokens = [tok for tok in re.split(r"\s+", clean_query) if tok]
        required_terms = [tok[1:].lower() for tok in tokens if tok.startswith("+") and len(tok) > 1]
        optional_terms = [tok.lower() for tok in tokens if not tok.startswith("+")]

        scored: list[tuple[int, str, dict]] = []
        for schema in all_schemas:
            name = schema.get("name", "")
            name_lower = name.lower()
            desc_lower = str(schema.get("description", "")).lower()
            props = schema.get("parameters", {}).get("properties", {})
            props_text = " ".join(
                f"{k} {v.get('description', '')}" for k, v in props.items() if isinstance(v, dict)
            ).lower()
            haystack = f"{name_lower} {name_lower.replace('_', ' ')} {desc_lower} {props_text}"

            if required_terms and not all(req in haystack for req in required_terms):
                continue

            score = 0
            for req in required_terms:
                if req in name_lower:
                    score += 10
                else:
                    score += 5
            for opt in optional_terms:
                if opt == name_lower:
                    score += 20
                elif opt in name_lower or opt in name_lower.replace("_", " "):
                    score += 8
                elif opt in desc_lower:
                    score += 4
                elif opt in props_text:
                    score += 2

            if score > 0 or (required_terms and not optional_terms):
                scored.append((score, name_lower, schema))

        scored.sort(key=lambda item: (-item[0], item[1]))
        matched = [item[2] for item in scored[:max_results]]

    audit_log("tool_search", {"query": clean_query, "matched": len(matched)}, "success")
    if not matched:
        return f"<functions>\n</functions>\nNo tools matched query '{clean_query}'."

    lines = ["<functions>"]
    for schema in matched:
        lines.append(f"<function>{json.dumps(schema, separators=(',', ':'))}</function>")
    lines.append("</functions>")
    return "\n".join(lines)

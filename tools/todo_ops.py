import json
from pathlib import Path
from typing import Any, List, Optional, Union

from tools.base import YOLO_HOME, audit_log
from tools.registry import register_tool

TODO_FILE_PATH = YOLO_HOME / "todos.json"

VALID_STATUSES = {"pending", "in_progress", "completed"}


def get_todos() -> List[dict]:
    """Return the persisted todo items as a list of dicts, or empty list."""
    if not TODO_FILE_PATH.exists():
        return []
    try:
        with open(TODO_FILE_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _render_todos(todos: List[dict]) -> str:
    """Format todos into an intuitive checklist display."""
    completed = sum(1 for t in todos if t.get("status") == "completed")
    total = len(todos)
    header = f"Task List ({completed}/{total} completed):"

    lines = [header]
    for idx, t in enumerate(todos, 1):
        tid = t.get("id", idx)
        content = t.get("content", "").strip()
        status = t.get("status", "pending")
        if status == "completed":
            badge = "[✓]"
            suffix = ""
        elif status == "in_progress":
            badge = "[▶]"
            suffix = " (in progress)"
        else:
            badge = "[ ]"
            suffix = ""
        lines.append(f"  {badge} {tid}. {content}{suffix}")

    return "\n".join(lines)


@register_tool()
def todo_write(todos: List[dict]) -> str:
    """Create or update the structured task/todo list for tracking multi-step progress.
    
    Each item in `todos` should be an object with:
      - id: unique identifier (int or string)
      - content: description of the task step
      - status: 'pending', 'in_progress', or 'completed'
      
    Rules:
      - Keep at most one task 'in_progress' at a time.
      - Mark completed steps as 'completed' and new steps as 'pending'.
    """
    if not isinstance(todos, list):
        err = "Error: `todos` must be a list of task objects."
        audit_log("todo_write", {"valid": False}, "error", err)
        return err

    in_progress_count = 0
    cleaned_todos = []

    for idx, item in enumerate(todos, 1):
        if not isinstance(item, dict):
            err = f"Error: Item {idx} is not an object: {item}"
            audit_log("todo_write", {"valid": False}, "error", err)
            return err

        content = str(item.get("content", "")).strip()
        if not content:
            err = f"Error: Item {idx} has empty 'content'."
            audit_log("todo_write", {"valid": False}, "error", err)
            return err

        status = str(item.get("status", "pending")).strip().lower()
        if status not in VALID_STATUSES:
            err = f"Error: Item '{content}' has invalid status '{status}'. Must be one of: {sorted(VALID_STATUSES)}"
            audit_log("todo_write", {"valid": False}, "error", err)
            return err

        if status == "in_progress":
            in_progress_count += 1

        cleaned_todos.append(
            {
                "id": item.get("id", idx),
                "content": content,
                "status": status,
            }
        )

    if in_progress_count > 1:
        err = (
            f"Error: {in_progress_count} tasks marked as 'in_progress'. "
            f"At most one task may be 'in_progress' simultaneously."
        )
        audit_log("todo_write", {"in_progress_count": in_progress_count}, "error", err)
        return err

    try:
        TODO_FILE_PATH.parent.mkdir(parents=True, exist_ok=True)
        with open(TODO_FILE_PATH, "w", encoding="utf-8") as f:
            json.dump(cleaned_todos, f, indent=2)

        audit_log("todo_write", {"count": len(cleaned_todos)}, "success")
        return _render_todos(cleaned_todos)
    except Exception as exc:
        err = f"Failed to persist todos to disk: {exc}"
        audit_log("todo_write", {}, "error", err)
        return err


@register_tool()
def todo_read() -> str:
    """Read the current session's structured task list and view completed/remaining steps."""
    if not TODO_FILE_PATH.exists():
        audit_log("todo_read", {"found": False}, "success")
        return "No active task list found. Call `todo_write` to initialize one."

    try:
        with open(TODO_FILE_PATH, "r", encoding="utf-8") as f:
            todos = json.load(f)
        if not isinstance(todos, list):
            return "No valid task list found."
        audit_log("todo_read", {"count": len(todos)}, "success")
        return _render_todos(todos)
    except Exception as exc:
        err = f"Error reading task list: {exc}"
        audit_log("todo_read", {}, "error", err)
        return err

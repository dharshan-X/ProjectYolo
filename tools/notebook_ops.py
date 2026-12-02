import json
from typing import Callable, Optional

from tools.base import audit_log, resolve_and_verify_path
from tools.registry import register_tool

VALID_EDIT_MODES = {"replace", "insert", "delete"}
VALID_CELL_TYPES = {"code", "markdown"}


def _format_cell_source(source: str) -> list[str]:
    """Convert a string into Jupyter notebook's standard list-of-lines format."""
    if not source:
        return []
    return source.splitlines(keepends=True)


@register_tool()
def edit_file_notebook(
    notebook_path: str,
    cell_number: int,
    new_source: str = "",
    cell_type: Optional[str] = None,
    edit_mode: str = "replace",
    confirm_func: Optional[Callable] = None,
) -> str:
    """Replace, insert, or delete a cell in a Jupyter notebook (.ipynb) file."""
    try:
        resolved = resolve_and_verify_path(notebook_path, confirm_func)
        if resolved.suffix.lower() != ".ipynb":
            err = f"Error: '{notebook_path}' is not a Jupyter notebook (.ipynb) file."
            audit_log("edit_file_notebook", {"notebook_path": notebook_path}, "error", err)
            return err

        if not resolved.is_file():
            err = f"Error: Notebook file '{notebook_path}' does not exist."
            audit_log("edit_file_notebook", {"notebook_path": notebook_path}, "error", err)
            return err

        mode = (edit_mode or "replace").strip().lower()
        if mode not in VALID_EDIT_MODES:
            err = f"Error: `edit_mode` must be one of {sorted(VALID_EDIT_MODES)}, got '{edit_mode}'."
            audit_log("edit_file_notebook", {"notebook_path": notebook_path, "edit_mode": edit_mode}, "error", err)
            return err

        if not isinstance(cell_number, int) or cell_number < 0:
            err = "Error: `cell_number` must be a non-negative integer (0-indexed)."
            audit_log("edit_file_notebook", {"notebook_path": notebook_path, "cell_number": cell_number}, "error", err)
            return err

        normalized_cell_type = cell_type.strip().lower() if isinstance(cell_type, str) and cell_type.strip() else None
        if normalized_cell_type is not None and normalized_cell_type not in VALID_CELL_TYPES:
            err = f"Error: `cell_type` must be 'code' or 'markdown', got '{cell_type}'."
            audit_log("edit_file_notebook", {"notebook_path": notebook_path, "cell_type": cell_type}, "error", err)
            return err

        try:
            notebook = json.loads(resolved.read_text(encoding="utf-8"))
        except Exception as exc:
            err = f"Error: Failed to parse '{notebook_path}' as valid JSON notebook: {exc}"
            audit_log("edit_file_notebook", {"notebook_path": notebook_path}, "error", err)
            return err

        if not isinstance(notebook, dict) or not isinstance(notebook.get("cells"), list):
            err = f"Error: '{notebook_path}' does not contain a valid top-level 'cells' array."
            audit_log("edit_file_notebook", {"notebook_path": notebook_path}, "error", err)
            return err

        cells = notebook["cells"]

        if mode == "insert":
            if normalized_cell_type is None:
                err = "Error: `cell_type` ('code' or 'markdown') is required when `edit_mode` is 'insert'."
                audit_log("edit_file_notebook", {"notebook_path": notebook_path, "edit_mode": mode}, "error", err)
                return err
            if cell_number > len(cells):
                err = f"Error: `cell_number` {cell_number} is out of bounds for inserting into notebook with {len(cells)} cells."
                audit_log("edit_file_notebook", {"notebook_path": notebook_path, "cell_number": cell_number}, "error", err)
                return err

            new_cell: dict = {
                "cell_type": normalized_cell_type,
                "metadata": {},
                "source": _format_cell_source(new_source),
            }
            if normalized_cell_type == "code":
                new_cell["execution_count"] = None
                new_cell["outputs"] = []

            cells.insert(cell_number, new_cell)
            action_summary = f"Inserted {normalized_cell_type} cell at index {cell_number} in {notebook_path} (total cells: {len(cells)})."

        elif mode == "delete":
            if cell_number >= len(cells):
                err = f"Error: `cell_number` {cell_number} is out of bounds for notebook with {len(cells)} cells."
                audit_log("edit_file_notebook", {"notebook_path": notebook_path, "cell_number": cell_number}, "error", err)
                return err

            removed = cells.pop(cell_number)
            removed_type = removed.get("cell_type", "unknown") if isinstance(removed, dict) else "unknown"
            action_summary = f"Deleted {removed_type} cell at index {cell_number} from {notebook_path} (total cells: {len(cells)})."

        else:  # replace
            if cell_number >= len(cells):
                err = f"Error: `cell_number` {cell_number} is out of bounds for notebook with {len(cells)} cells."
                audit_log("edit_file_notebook", {"notebook_path": notebook_path, "cell_number": cell_number}, "error", err)
                return err

            existing = cells[cell_number]
            if not isinstance(existing, dict):
                existing = {}
            target_type = normalized_cell_type or existing.get("cell_type", "code")
            updated_cell: dict = {
                "cell_type": target_type,
                "metadata": existing.get("metadata", {}) if isinstance(existing.get("metadata"), dict) else {},
                "source": _format_cell_source(new_source),
            }
            if "id" in existing:
                updated_cell["id"] = existing["id"]
            if target_type == "code":
                updated_cell["execution_count"] = None
                updated_cell["outputs"] = []

            cells[cell_number] = updated_cell
            action_summary = f"Replaced cell {cell_number} ({target_type}) in {notebook_path}."

        resolved.write_text(json.dumps(notebook, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        audit_log(
            "edit_file_notebook",
            {"notebook_path": notebook_path, "cell_number": cell_number, "edit_mode": mode},
            "success",
        )
        return action_summary
    except Exception as exc:
        audit_log("edit_file_notebook", {"notebook_path": notebook_path, "cell_number": cell_number}, "error", str(exc))
        return f"Error editing notebook: {exc}"

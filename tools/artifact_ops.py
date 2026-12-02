import datetime
import os
from pathlib import Path
from typing import Callable, Optional

from tools.artifact_validation import format_validation_report, validate_artifact_file
from tools.base import YOLO_ARTIFACTS, audit_log
from tools.registry import register_tool

ARTIFACTS_DIR = YOLO_ARTIFACTS


@register_tool()
def create_artifact(name: str, content: str, file_type: str = "md") -> str:
    """Create a persistent, high-quality deliverable in the artifacts directory."""
    try:
        if not isinstance(content, str) or not content.strip():
            err = "Error: `content` must be a non-empty string."
            audit_log("create_artifact", {"name": name}, "error", err)
            return err

        # Ensure the artifacts directory exists
        base_path = Path(ARTIFACTS_DIR)
        base_path.mkdir(parents=True, exist_ok=True)

        # Sanitize name and type to prevent path traversal
        safe_name = "".join(c for c in name.lower().replace(" ", "_") if c.isalnum() or c in ("_", "-"))
        if not safe_name:
            safe_name = "artifact"
        safe_type = "".join(c for c in str(file_type) if c.isalnum()).lower()
        if not safe_type:
            safe_type = "md"

        timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        filename = f"{safe_name}_{timestamp}.{safe_type}"
        file_path = base_path / filename

        # Write the content
        file_path.write_text(content, encoding="utf-8")

        report = validate_artifact_file(
            file_path,
            expected_type=safe_type,
            confirm_func=lambda *_: True,
        )
        if not report["valid"]:
            file_path.unlink(missing_ok=True)
            err_msg = "; ".join(report["errors"])
            audit_log("create_artifact", {"name": name, "file": filename}, "error", err_msg)
            return f"Error creating artifact `{filename}`: Validation failed ({err_msg})."

        audit_log("create_artifact", {"name": name, "file": filename}, "success")
        return (
            f"Artifact created and validated successfully: `{filename}` "
            f"({report['size_bytes']} bytes, `{report['mime_type']}`). View it at `{file_path}`."
        )
    except Exception as e:
        audit_log("create_artifact", {"name": name}, "error", str(e))
        return f"Error creating artifact: {e}"


@register_tool()
def validate_artifact(
    path: str,
    expected_type: str = "",
    min_size_bytes: int = 0,
    max_size_bytes: int = 0,
    check_render: bool = True,
    check_reopen: bool = True,
    check_dependencies: bool = True,
    confirm_func: Optional[Callable] = None,
) -> str:
    """Validate a generated file across 9 checks: existence, size plausibility, format/MIME, internal structure, renderability, corruption, metadata, dependencies, and reopenability."""
    try:
        report = validate_artifact_file(
            path=path,
            expected_type=expected_type,
            min_size_bytes=min_size_bytes,
            max_size_bytes=max_size_bytes,
            check_render=check_render,
            check_reopen=check_reopen,
            check_dependencies=check_dependencies,
            confirm_func=confirm_func,
        )
        status = "success" if report["valid"] else "error"
        audit_log(
            "validate_artifact",
            {"path": path, "expected_type": expected_type, "valid": report["valid"]},
            status,
            "; ".join(report["errors"]) if report["errors"] else "All 9 checks passed",
        )
        formatted = format_validation_report(report)
        if not report["valid"]:
            return f"Error: Artifact validation failed for `{path}`.\n{formatted}"
        return formatted
    except Exception as e:
        audit_log("validate_artifact", {"path": path}, "error", str(e))
        return f"Error validating artifact: {e}"


@register_tool()
def list_artifacts() -> str:
    """List all deliverables currently stored in the artifacts directory."""
    try:
        base_path = Path(ARTIFACTS_DIR)
        if not base_path.exists() or not any(base_path.iterdir()):
            return "No artifacts have been generated yet."

        artifacts = []
        # Sort by modification time (newest first)
        for item in sorted(base_path.iterdir(), key=os.path.getmtime, reverse=True):
            if item.is_file():
                size = item.stat().st_size
                mtime = datetime.datetime.fromtimestamp(item.stat().st_mtime).strftime(
                    "%Y-%m-%d %H:%M"
                )
                artifacts.append(f"• `{item.name}` ({size} bytes, {mtime})")

        audit_log("list_artifacts", {}, "success")
        return "Generated Artifacts:\n" + "\n".join(artifacts)
    except Exception as e:
        audit_log("list_artifacts", {}, "error", str(e))
        return f"Error listing artifacts: {e}"


@register_tool()
def get_latest_artifact() -> str:
    """Return the newest artifact as a direct upload signal for Telegram after verifying its integrity."""
    try:
        base_path = Path(ARTIFACTS_DIR)
        if not base_path.exists():
            return "Error: Artifacts directory does not exist yet."

        files = [p for p in base_path.iterdir() if p.is_file()]
        if not files:
            return "Error: No artifacts available to send."

        latest = max(files, key=lambda p: p.stat().st_mtime)
        report = validate_artifact_file(latest, confirm_func=lambda *_: True)
        if not report["valid"]:
            err_msg = "; ".join(report["errors"])
            audit_log("get_latest_artifact", {"file": latest.name}, "error", err_msg)
            return f"Error: Latest artifact `{latest.name}` failed validation ({err_msg})."

        audit_log("get_latest_artifact", {"file": latest.name}, "success")
        return f"__SEND_FILE__:{latest.resolve()}"
    except Exception as e:
        audit_log("get_latest_artifact", {}, "error", str(e))
        return f"Error getting latest artifact: {e}"

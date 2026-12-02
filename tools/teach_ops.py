import datetime
import json
from typing import Optional

from tools.base import YOLO_HOME, audit_log
from tools.registry import register_tool

TEACH_SESSION_FILE = YOLO_HOME / "teach_session.json"


def _load_teach_session() -> dict:
    if not TEACH_SESSION_FILE.exists():
        return {"active": False, "steps": []}
    try:
        data = json.loads(TEACH_SESSION_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {"active": False, "steps": []}
    except Exception:
        return {"active": False, "steps": []}


def _save_teach_session(session_data: dict) -> None:
    TEACH_SESSION_FILE.parent.mkdir(parents=True, exist_ok=True)
    TEACH_SESSION_FILE.write_text(json.dumps(session_data, indent=2), encoding="utf-8")


@register_tool()
def request_teach_access(app_name: str, goal: str) -> str:
    """Activate interactive Teach Mode to guide the user step-by-step through an application or workflow."""
    if not isinstance(app_name, str) or not app_name.strip():
        err = "Error: `app_name` must be a non-empty string."
        audit_log("request_teach_access", {"app_name": app_name}, "error", err)
        return err

    if not isinstance(goal, str) or not goal.strip():
        err = "Error: `goal` must be a non-empty string describing the learning objective."
        audit_log("request_teach_access", {"goal": goal}, "error", err)
        return err

    session_data = {
        "active": True,
        "app_name": app_name.strip(),
        "goal": goal.strip(),
        "started_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "steps": [],
    }
    try:
        _save_teach_session(session_data)
    except Exception as exc:
        err = f"Error: Could not initialize Teach Mode session: {exc}"
        audit_log("request_teach_access", {"app_name": app_name}, "error", err)
        return err

    audit_log(
        "request_teach_access",
        {"app_name": app_name.strip(), "goal": goal.strip()},
        "success",
    )
    return (
        f"Teach Mode activated for `{app_name.strip()}`.\n"
        f"Learning Goal: {goal.strip()}\n"
        f"Use `teach_step` to present each concise step with an `anchor` and `expected_action`."
    )


@register_tool()
def teach_step(
    instruction: str,
    anchor: Optional[str] = None,
    expected_action: Optional[str] = None,
    step_number: Optional[int] = None,
    total_steps: Optional[int] = None,
) -> str:
    """Present a single guided step in Teach Mode with an optional UI anchor and expected user action."""
    if not isinstance(instruction, str) or not instruction.strip():
        err = "Error: `instruction` must be a non-empty string."
        audit_log("teach_step", {"valid": False}, "error", err)
        return err

    session_data = _load_teach_session()
    steps = session_data.get("steps") if isinstance(session_data.get("steps"), list) else []
    current_step = step_number if isinstance(step_number, int) and step_number >= 1 else len(steps) + 1

    step_record = {
        "step_number": current_step,
        "total_steps": total_steps if isinstance(total_steps, int) and total_steps >= current_step else None,
        "instruction": instruction.strip(),
        "anchor": (anchor or "").strip() or None,
        "expected_action": (expected_action or "").strip() or None,
        "created_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
    }
    steps.append(step_record)
    session_data["active"] = True
    session_data["steps"] = steps
    try:
        _save_teach_session(session_data)
    except Exception:
        pass

    step_label = (
        f"Step {current_step}/{total_steps}"
        if step_record["total_steps"]
        else f"Step {current_step}"
    )
    lines = [f"### [Teach Mode — {step_label}]"]
    if session_data.get("app_name"):
        lines.append(f"**Target**: `{session_data['app_name']}`")
    if step_record["anchor"]:
        lines.append(f"**Anchor**: `{step_record['anchor']}`")
    lines.append(f"**Instruction**: {step_record['instruction']}")
    if step_record["expected_action"]:
        lines.append(f"**Your Turn**: {step_record['expected_action']}")

    audit_log(
        "teach_step",
        {"step_number": current_step, "anchor": step_record["anchor"]},
        "success",
    )
    return "\n".join(lines)

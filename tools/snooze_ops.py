import datetime
import json
import uuid
from typing import Optional

from tools.base import YOLO_HOME, audit_log
from tools.registry import register_tool

SNOOZE_FILE = YOLO_HOME / "snoozes.json"
MIN_DELAY_SECONDS = 60
MAX_DELAY_SECONDS = 3600


@register_tool()
def snooze(
    delay_seconds: int,
    reason: str,
    prompt: Optional[str] = None,
    user_id: int = 1,
) -> str:
    """Schedule a delayed wake-up timer (clamped between 60 and 3600 seconds) with a concrete reason."""
    if not isinstance(delay_seconds, int):
        err = "Error: `delay_seconds` must be an integer."
        audit_log("snooze", {"delay_seconds": delay_seconds}, "error", err)
        return err

    if not isinstance(reason, str) or not reason.strip():
        err = "Error: `reason` must be a non-empty string explaining why Ciel is snoozing."
        audit_log("snooze", {"reason": reason}, "error", err)
        return err

    clamped_delay = max(MIN_DELAY_SECONDS, min(MAX_DELAY_SECONDS, delay_seconds))
    was_clamped = clamped_delay != delay_seconds

    now = datetime.datetime.now(datetime.timezone.utc)
    wake_at = now + datetime.timedelta(seconds=clamped_delay)
    snooze_id = f"snz_{uuid.uuid4().hex[:8]}"

    record = {
        "snooze_id": snooze_id,
        "user_id": user_id,
        "requested_delay_seconds": delay_seconds,
        "delay_seconds": clamped_delay,
        "reason": reason.strip(),
        "prompt": (prompt or "").strip() or None,
        "created_at": now.isoformat(),
        "wake_at": wake_at.isoformat(),
        "status": "scheduled",
    }

    try:
        SNOOZE_FILE.parent.mkdir(parents=True, exist_ok=True)
        existing = []
        if SNOOZE_FILE.exists():
            try:
                existing = json.loads(SNOOZE_FILE.read_text(encoding="utf-8"))
                if not isinstance(existing, list):
                    existing = []
            except Exception:
                existing = []
        existing.append(record)
        SNOOZE_FILE.write_text(json.dumps(existing[-100:], indent=2), encoding="utf-8")
    except Exception as exc:
        err = f"Error: Failed to persist snooze schedule: {exc}"
        audit_log("snooze", {"snooze_id": snooze_id}, "error", err)
        return err

    clamp_note = (
        f" (clamped from {delay_seconds}s to [{MIN_DELAY_SECONDS}, {MAX_DELAY_SECONDS}]s range)"
        if was_clamped
        else ""
    )
    audit_log(
        "snooze",
        {"snooze_id": snooze_id, "delay_seconds": clamped_delay, "reason": reason.strip()},
        "success",
    )
    return (
        f"Snooze `{snooze_id}` scheduled for {clamped_delay} seconds{clamp_note}.\n"
        f"Wake time (UTC): {wake_at.strftime('%Y-%m-%d %H:%M:%S UTC')}\n"
        f"Reason: {reason.strip()}"
    )

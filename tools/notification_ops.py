import datetime
import json
import os
import shutil
import subprocess
from typing import Optional

from tools.base import YOLO_HOME, audit_log
from tools.registry import register_tool

NOTIFICATIONS_FILE = YOLO_HOME / "notifications.json"
VALID_URGENCIES = {"low", "normal", "critical"}


@register_tool()
def push_notification(
    message: str,
    title: str = "Ciel",
    urgency: str = "normal",
) -> str:
    """Send a concise single-line notification to the user's desktop and notification log."""
    if not isinstance(message, str) or not message.strip():
        err = "Error: `message` must be a non-empty string."
        audit_log("push_notification", {"valid": False}, "error", err)
        return err

    single_line_msg = " ".join(line.strip() for line in message.splitlines() if line.strip())
    clean_title = " ".join(line.strip() for line in (title or "Ciel").splitlines() if line.strip()) or "Ciel"
    clean_urgency = (urgency or "normal").strip().lower()
    if clean_urgency not in VALID_URGENCIES:
        err = f"Error: `urgency` must be one of {sorted(VALID_URGENCIES)}, got '{urgency}'."
        audit_log("push_notification", {"urgency": urgency}, "error", err)
        return err

    channels_delivered: list[str] = []

    # 1. Desktop notification via notify-send (Linux) or osascript (macOS)
    notify_send = shutil.which("notify-send")
    if notify_send and (os.getenv("DISPLAY") or os.getenv("WAYLAND_DISPLAY") or os.getenv("DBUS_SESSION_BUS_ADDRESS")):
        try:
            proc = subprocess.run(
                [notify_send, "-u", clean_urgency, "-a", "Ciel", clean_title, single_line_msg],
                capture_output=True,
                text=True,
                timeout=5,
            )
            if proc.returncode == 0:
                channels_delivered.append("desktop (notify-send)")
        except Exception:
            pass
    elif shutil.which("osascript"):
        try:
            script = f'display notification {json.dumps(single_line_msg)} with title {json.dumps(clean_title)}'
            proc = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=5)
            if proc.returncode == 0:
                channels_delivered.append("desktop (osascript)")
        except Exception:
            pass

    # 2. Persist to YOLO_HOME/notifications.json so TUI / Desktop Bridge can surface it
    entry = {
        "title": clean_title,
        "message": single_line_msg,
        "urgency": clean_urgency,
        "channels": channels_delivered or ["notification_log"],
        "created_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
    }
    try:
        NOTIFICATIONS_FILE.parent.mkdir(parents=True, exist_ok=True)
        existing = []
        if NOTIFICATIONS_FILE.exists():
            try:
                existing = json.loads(NOTIFICATIONS_FILE.read_text(encoding="utf-8"))
                if not isinstance(existing, list):
                    existing = []
            except Exception:
                existing = []
        existing.append(entry)
        NOTIFICATIONS_FILE.write_text(json.dumps(existing[-100:], indent=2), encoding="utf-8")
        if not channels_delivered:
            channels_delivered.append("notification_log")
    except Exception as exc:
        if not channels_delivered:
            err = f"Error: Failed to deliver or persist notification: {exc}"
            audit_log("push_notification", {"title": clean_title}, "error", err)
            return err

    audit_log(
        "push_notification",
        {"title": clean_title, "urgency": clean_urgency, "channels": channels_delivered},
        "success",
    )
    return (
        f"Notification dispatched [{clean_urgency}] via {', '.join(channels_delivered)}: "
        f"{clean_title} — {single_line_msg}"
    )

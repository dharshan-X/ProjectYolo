import datetime
import json
import os
import re
import urllib.error
import urllib.request
import uuid
from typing import Optional

from tools.base import YOLO_HOME, audit_log
from tools.registry import register_tool

TRIGGERS_FILE = YOLO_HOME / "triggers.json"
VALID_ACTIONS = {"list", "get", "create", "update", "run"}
TRIGGER_ID_RE = re.compile(r"^[\w-]+$")


def _load_triggers() -> list[dict]:
    if not TRIGGERS_FILE.exists():
        return []
    try:
        data = json.loads(TRIGGERS_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _save_triggers(triggers: list[dict]) -> None:
    TRIGGERS_FILE.parent.mkdir(parents=True, exist_ok=True)
    TRIGGERS_FILE.write_text(json.dumps(triggers, indent=2), encoding="utf-8")


def _try_remote_api(action: str, trigger_id: Optional[str], body: Optional[dict]) -> Optional[str]:
    base_url = os.getenv("YOLO_REMOTE_TRIGGER_URL", "").strip().rstrip("/")
    token = os.getenv("YOLO_REMOTE_TRIGGER_TOKEN", "").strip()
    if not base_url or not token:
        return None

    method_and_path = {
        "list": ("GET", f"{base_url}/v1/code/triggers"),
        "get": ("GET", f"{base_url}/v1/code/triggers/{trigger_id}"),
        "create": ("POST", f"{base_url}/v1/code/triggers"),
        "update": ("POST", f"{base_url}/v1/code/triggers/{trigger_id}"),
        "run": ("POST", f"{base_url}/v1/code/triggers/{trigger_id}/run"),
    }[action]
    method, url = method_and_path
    data_bytes = json.dumps(body or {}).encode("utf-8") if method == "POST" else None
    req = urllib.request.Request(
        url,
        data=data_bytes,
        method=method,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            payload = resp.read().decode("utf-8", errors="replace")
            return f"HTTP {resp.status}\n{payload}"
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")
        return f"Error: Remote trigger API returned HTTP {exc.code}: {err_body}"
    except Exception as exc:
        return f"Error contacting remote trigger API: {exc}"


@register_tool()
def remote_trigger(
    action: str,
    trigger_id: Optional[str] = None,
    body: Optional[dict] = None,
) -> str:
    """List, inspect, create, update, or execute scheduled agent triggers (`list`, `get`, `create`, `update`, `run`)."""
    clean_action = (action or "").strip().lower()
    if clean_action not in VALID_ACTIONS:
        err = f"Error: `action` must be one of {sorted(VALID_ACTIONS)}, got '{action}'."
        audit_log("remote_trigger", {"action": action}, "error", err)
        return err

    if clean_action in {"get", "update", "run"}:
        if not trigger_id or not isinstance(trigger_id, str) or not TRIGGER_ID_RE.match(trigger_id.strip()):
            err = f"Error: `trigger_id` matching ^[\\w-]+$ is required for action '{clean_action}'."
            audit_log("remote_trigger", {"action": clean_action, "trigger_id": trigger_id}, "error", err)
            return err
        trigger_id = trigger_id.strip()

    if clean_action in {"create", "update"}:
        if not isinstance(body, dict) or not body:
            err = f"Error: `body` must be a non-empty object for action '{clean_action}'."
            audit_log("remote_trigger", {"action": clean_action}, "error", err)
            return err

    remote_resp = _try_remote_api(clean_action, trigger_id, body)
    if remote_resp is not None:
        audit_log("remote_trigger", {"action": clean_action, "trigger_id": trigger_id, "remote": True}, "success")
        return remote_resp

    triggers = _load_triggers()
    now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()

    if clean_action == "list":
        audit_log("remote_trigger", {"action": "list", "count": len(triggers)}, "success")
        return json.dumps({"triggers": triggers, "total": len(triggers)}, indent=2)

    if clean_action == "get":
        found = next((t for t in triggers if t.get("trigger_id") == trigger_id), None)
        if not found:
            err = f"Error: Trigger '{trigger_id}' not found."
            audit_log("remote_trigger", {"action": "get", "trigger_id": trigger_id}, "error", err)
            return err
        audit_log("remote_trigger", {"action": "get", "trigger_id": trigger_id}, "success")
        return json.dumps(found, indent=2)

    if clean_action == "create":
        assert isinstance(body, dict)
        new_id = str(body.get("trigger_id") or f"trig_{uuid.uuid4().hex[:8]}").strip()
        if not TRIGGER_ID_RE.match(new_id):
            return "Error: `trigger_id` in body must match ^[\\w-]+$."
        if any(t.get("trigger_id") == new_id for t in triggers):
            return f"Error: Trigger '{new_id}' already exists."
        record = {
            "trigger_id": new_id,
            "name": str(body.get("name", new_id)),
            "cron_expression": str(body.get("cron_expression", "0 * * * *")),
            "prompt": str(body.get("prompt", "")),
            "enabled": bool(body.get("enabled", True)),
            "created_at": now_iso,
            "updated_at": now_iso,
            "last_run_at": None,
            "run_count": 0,
        }
        for k, v in body.items():
            if k not in record:
                record[k] = v
        triggers.append(record)
        _save_triggers(triggers)
        audit_log("remote_trigger", {"action": "create", "trigger_id": new_id}, "success")
        return json.dumps({"status": "created", "trigger": record}, indent=2)

    if clean_action == "update":
        assert isinstance(body, dict)
        found = next((t for t in triggers if t.get("trigger_id") == trigger_id), None)
        if not found:
            err = f"Error: Trigger '{trigger_id}' not found."
            audit_log("remote_trigger", {"action": "update", "trigger_id": trigger_id}, "error", err)
            return err
        for k, v in body.items():
            if k != "trigger_id":
                found[k] = v
        found["updated_at"] = now_iso
        _save_triggers(triggers)
        audit_log("remote_trigger", {"action": "update", "trigger_id": trigger_id}, "success")
        return json.dumps({"status": "updated", "trigger": found}, indent=2)

    # run
    found = next((t for t in triggers if t.get("trigger_id") == trigger_id), None)
    if not found:
        err = f"Error: Trigger '{trigger_id}' not found."
        audit_log("remote_trigger", {"action": "run", "trigger_id": trigger_id}, "error", err)
        return err

    found["last_run_at"] = now_iso
    found["run_count"] = int(found.get("run_count", 0)) + 1
    _save_triggers(triggers)
    run_id = f"run_{uuid.uuid4().hex[:8]}"
    audit_log("remote_trigger", {"action": "run", "trigger_id": trigger_id, "run_id": run_id}, "success")
    return json.dumps(
        {
            "status": "triggered",
            "run_id": run_id,
            "trigger_id": trigger_id,
            "triggered_at": now_iso,
            "prompt": found.get("prompt", ""),
        },
        indent=2,
    )

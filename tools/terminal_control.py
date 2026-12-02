import datetime
import json
import os
import re
import signal
import subprocess
import time
from pathlib import Path
from typing import Any

from tools.base import (
    YOLO_HOME,
    authorize_directory,
    audit_log,
    get_authorized_directories,
    revoke_directory,
)
from tools.registry import register_tool

SHELL_HISTORY_FILE = YOLO_HOME / "shell_history.json"
MAX_HISTORY_ENTRIES = 500

_EPHEMERAL_ENV_KEYS = frozenset(
    {
        "_",
        "PWD",
        "OLDPWD",
        "SHLVL",
        "RANDOM",
        "SECONDS",
        "LINENO",
        "HISTCMD",
        "EPOCHREALTIME",
        "EPOCHSECONDS",
        "PIPESTATUS",
        "FUNCNAME",
        "GROUPS",
        "EUID",
        "UID",
        "PPID",
        "SHELLOPTS",
        "BASHOPTS",
        "LS_COLORS",
    }
)

_SECRET_ASSIGNMENT_RE = re.compile(
    r"(?i)\b([A-Z0-9_]*(?:KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL)[A-Z0-9_]*)=([^\s;|&\"']+|\"[^\"]*\"|'[^']*')"
)

_PROMPT_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"(?i)(?:\[sudo\]\s*)?password(?:\s+for\s+[^\s:]+)?\s*:\s*$"), "password prompt"),
    (re.compile(r"(?i)enter\s+passphrase[^:]*:\s*$"), "passphrase prompt"),
    (re.compile(r"(?i)(?:\[y/n\]|\[yes/no\]|\(y/n\)|\(yes/no\))\s*:?\s*$"), "confirmation prompt"),
    (re.compile(r"(?i)(?:continue|proceed|overwrite|are you sure)\?\s*(?:\[[^\]]+\]|\([^\)]+\))?\s*:?\s*$"), "confirmation prompt"),
    (re.compile(r"(?:>>>|\.\.\.|\(Pdb\)|ipdb>|In \[\d+\]:)\s*$"), "interactive REPL/debugger prompt"),
    (re.compile(r"(?i)(?:username|login|token|api key|enter [a-z0-9 _-]+|select [a-z0-9 _-]+|choice)\s*:\s*$"), "interactive input prompt"),
]


class PersistentShellState:
    """Maintains persistent working directory, environment variables, and command history across shell calls."""

    def __init__(self) -> None:
        self._cwd: str | None = None
        self.env_overrides: dict[str, str] = {}
        self.env_unset: set[str] = set()
        self.history: list[dict[str, Any]] = []
        self._next_id: int = 1
        self._load_history()

    def get_cwd(self) -> str:
        if self._cwd and os.path.isdir(self._cwd):
            return self._cwd
        return os.getcwd()

    def set_cwd(self, new_cwd: str | Path) -> str:
        expanded = Path(str(new_cwd)).expanduser().resolve(strict=False)
        if not expanded.is_dir():
            raise FileNotFoundError(f"Directory does not exist: {expanded}")
        try:
            authorize_directory(expanded)
        except PermissionError:
            pass
        self._cwd = str(expanded)
        return self._cwd

    def build_env(self) -> dict[str, str]:
        env = dict(os.environ)
        for key in self.env_unset:
            env.pop(key, None)
        env.update(self.env_overrides)
        env["PWD"] = self.get_cwd()
        return env

    def set_env(self, name: str, value: str) -> None:
        key = name.strip()
        if not key or not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", key):
            raise ValueError(f"Invalid environment variable name: '{name}'")
        self.env_unset.discard(key)
        self.env_overrides[key] = str(value)

    def unset_env(self, name: str) -> bool:
        key = name.strip()
        existed = key in self.env_overrides or key in os.environ
        self.env_overrides.pop(key, None)
        self.env_unset.add(key)
        return existed

    def get_env(self, name: str) -> str | None:
        key = name.strip()
        if key in self.env_unset:
            return None
        if key in self.env_overrides:
            return self.env_overrides[key]
        return os.environ.get(key)

    def reset(self, cwd: str | Path | None = None) -> None:
        self._cwd = str(Path(cwd).expanduser().resolve(strict=False)) if cwd else None
        self.env_overrides.clear()
        self.env_unset.clear()

    def sync_from_state_files(
        self,
        cwd_file: Path,
        env_file: Path,
        baseline_env: dict[str, str],
        baseline_cwd: str = "",
    ) -> None:
        if cwd_file.is_file():
            try:
                raw_cwd = cwd_file.read_text(encoding="utf-8", errors="replace").strip()
                if raw_cwd and os.path.isdir(raw_cwd):
                    if not baseline_cwd or os.path.realpath(raw_cwd) != os.path.realpath(baseline_cwd) or self._cwd:
                        self.set_cwd(raw_cwd)
            except Exception:
                pass

        if env_file.is_file():
            try:
                raw_bytes = env_file.read_bytes()
                if raw_bytes:
                    captured: dict[str, str] = {}
                    for entry in raw_bytes.split(b"\x00"):
                        if not entry or b"=" not in entry:
                            continue
                        k_bytes, v_bytes = entry.split(b"=", 1)
                        k = k_bytes.decode("utf-8", errors="replace")
                        v = v_bytes.decode("utf-8", errors="replace")
                        if _is_ignored_env_key(k):
                            continue
                        captured[k] = v

                    for k, v in captured.items():
                        if baseline_env.get(k) != v or k in self.env_overrides:
                            self.env_overrides[k] = v
                            self.env_unset.discard(k)

                    for prev_key in list(self.env_overrides.keys()):
                        if prev_key not in captured and not _is_ignored_env_key(prev_key):
                            self.env_overrides.pop(prev_key, None)
                            self.env_unset.add(prev_key)

                    for base_key in baseline_env:
                        if base_key not in captured and not _is_ignored_env_key(base_key):
                            self.env_unset.add(base_key)
            except Exception:
                pass

    def record_command(
        self,
        command: str,
        cwd: str,
        exit_code: int,
        duration_ms: float,
        shell: str = "bash",
    ) -> dict[str, Any]:
        entry = {
            "id": self._next_id,
            "timestamp": datetime.datetime.now().isoformat(timespec="seconds"),
            "command": command,
            "cwd": cwd,
            "exit_code": int(exit_code),
            "duration_ms": round(float(duration_ms), 1),
            "shell": shell,
        }
        self._next_id += 1
        self.history.append(entry)
        if len(self.history) > MAX_HISTORY_ENTRIES:
            self.history = self.history[-MAX_HISTORY_ENTRIES:]
        self._save_history()
        return entry

    def list_history(self, limit: int = 20, pattern: str = "") -> list[dict[str, Any]]:
        items = self.history
        if pattern:
            try:
                rx = re.compile(pattern, re.IGNORECASE)
                items = [e for e in items if rx.search(e["command"]) or rx.search(e.get("cwd", ""))]
            except re.error:
                needle = pattern.lower()
                items = [e for e in items if needle in e["command"].lower()]
        return items[-max(1, limit) :]

    def get_history_entry(self, command_id: int = 0, pattern: str = "") -> dict[str, Any] | None:
        if not self.history:
            return None
        if command_id < 0:
            idx = len(self.history) + command_id
            if 0 <= idx < len(self.history):
                return self.history[idx]
            return None
        if command_id > 0:
            for entry in reversed(self.history):
                if entry["id"] == command_id:
                    return entry
            return None
        if pattern:
            matches = self.list_history(limit=1, pattern=pattern)
            return matches[-1] if matches else None
        return self.history[-1]

    def clear_history(self) -> int:
        count = len(self.history)
        self.history.clear()
        self._next_id = 1
        self._save_history()
        return count

    def _load_history(self) -> None:
        if not SHELL_HISTORY_FILE.is_file():
            return
        try:
            data = json.loads(SHELL_HISTORY_FILE.read_text(encoding="utf-8"))
            if isinstance(data, list):
                self.history = [e for e in data if isinstance(e, dict) and "command" in e][-MAX_HISTORY_ENTRIES:]
                if self.history:
                    self._next_id = max(int(e.get("id", 0)) for e in self.history) + 1
        except Exception:
            pass

    def _save_history(self) -> None:
        try:
            SHELL_HISTORY_FILE.parent.mkdir(parents=True, exist_ok=True)
            redacted = []
            for entry in self.history[-MAX_HISTORY_ENTRIES:]:
                copy_entry = dict(entry)
                copy_entry["command"] = _SECRET_ASSIGNMENT_RE.sub(r"\1=<REDACTED>", copy_entry["command"])
                redacted.append(copy_entry)
            SHELL_HISTORY_FILE.write_text(json.dumps(redacted, indent=2), encoding="utf-8")
        except Exception:
            pass


SHELL_STATE = PersistentShellState()


def detect_interactive_prompt(output_text: str) -> str | None:
    """Inspect cleaned terminal output and return the prompt kind if waiting for interactive user input."""
    if not output_text:
        return None
    lines = [ln for ln in output_text.splitlines() if ln.strip()]
    if not lines:
        return None
    tail = lines[-1]
    for pattern, label in _PROMPT_PATTERNS:
        if pattern.search(tail):
            return f"{label}: {tail.strip()}"
    return None


@register_tool()
def terminal_env(
    action: str = "list",
    name: str = "",
    value: str = "",
) -> str:
    """Manage persistent shell environment variables, working directory, and authorized project directories."""
    act = (action or "list").strip().lower()
    try:
        if act == "list":
            lines = [
                f"Persistent CWD: {SHELL_STATE.get_cwd()}",
                f"Authorized Directories ({len(get_authorized_directories())}):",
            ]
            for d in get_authorized_directories():
                lines.append(f"  - {d}")
            if SHELL_STATE.env_overrides:
                lines.append(f"Persistent Environment Overrides ({len(SHELL_STATE.env_overrides)}):")
                for k, v in sorted(SHELL_STATE.env_overrides.items()):
                    shown = "<REDACTED>" if any(s in k.upper() for s in ("KEY", "TOKEN", "SECRET", "PASSWORD")) else v
                    lines.append(f"  {k}={shown}")
            else:
                lines.append("Persistent Environment Overrides: (none)")
            if SHELL_STATE.env_unset:
                lines.append(f"Unset Variables: {', '.join(sorted(SHELL_STATE.env_unset))}")
            result = "\n".join(lines)
            audit_log("terminal_env", {"action": act}, "success")
            return result

        if act == "get":
            key = name.strip()
            if not key:
                return "Error: `name` is required for action='get'."
            if key.upper() in ("PWD", "CWD"):
                val = SHELL_STATE.get_cwd()
            else:
                val = SHELL_STATE.build_env().get(key)
            audit_log("terminal_env", {"action": act, "name": key}, "success")
            return f"{key}={val}" if val is not None else f"Variable '{key}' is not set."

        if act == "set":
            SHELL_STATE.set_env(name, value)
            audit_log("terminal_env", {"action": act, "name": name}, "success")
            return f"Persistent environment variable '{name.strip()}' set."

        if act == "unset":
            if not name.strip():
                return "Error: `name` is required for action='unset'."
            SHELL_STATE.unset_env(name)
            audit_log("terminal_env", {"action": act, "name": name}, "success")
            return f"Persistent environment variable '{name.strip()}' unset."

        if act in ("set_cwd", "cd"):
            target = value.strip() or name.strip()
            if not target:
                return "Error: Provide directory path in `value` (or `name`) for action='set_cwd'."
            new_cwd = SHELL_STATE.set_cwd(target)
            audit_log("terminal_env", {"action": act, "cwd": new_cwd}, "success")
            return f"Persistent working directory set to '{new_cwd}'."

        if act == "authorize_dir":
            target = value.strip() or name.strip()
            if not target:
                return "Error: Provide directory path in `value` (or `name`) for action='authorize_dir'."
            resolved = authorize_directory(target)
            audit_log("terminal_env", {"action": act, "directory": str(resolved)}, "success")
            return f"Authorized directory '{resolved}' for full workspace access."

        if act == "revoke_dir":
            target = value.strip() or name.strip()
            if not target:
                return "Error: Provide directory path in `value` (or `name`) for action='revoke_dir'."
            revoke_directory(target)
            audit_log("terminal_env", {"action": act, "directory": target}, "success")
            return f"Revoked directory authorization for '{target}'."

        if act == "reset":
            SHELL_STATE.reset()
            audit_log("terminal_env", {"action": act}, "success")
            return f"Reset persistent shell state. CWD is now '{SHELL_STATE.get_cwd()}'."

        err = (
            f"Error: Unknown action '{action}'. Valid actions: "
            "list, get, set, unset, set_cwd, authorize_dir, revoke_dir, reset."
        )
        audit_log("terminal_env", {"action": action}, "error", err)
        return err
    except Exception as exc:
        audit_log("terminal_env", {"action": action, "name": name}, "error", str(exc))
        return f"Error in terminal_env: {exc}"


@register_tool()
def terminal_history(
    action: str = "list",
    command_id: int = 0,
    pattern: str = "",
    limit: int = 20,
) -> str:
    """Inspect, search, clear, or replay persistent shell command history."""
    act = (action or "list").strip().lower()
    try:
        if act in ("list", "search"):
            entries = SHELL_STATE.list_history(limit=limit, pattern=pattern)
            audit_log("terminal_history", {"action": act, "count": len(entries)}, "success")
            if not entries:
                return "No matching shell history entries found."
            lines = [f"### Shell History ({len(entries)} entries):"]
            for item in entries:
                lines.append(
                    f"[{item['id']}] ({item['timestamp']}) [{item.get('shell', 'bash')}] "
                    f"cwd={item['cwd']} exit={item['exit_code']} ({item['duration_ms']}ms)\n"
                    f"    $ {item['command']}"
                )
            return "\n".join(lines)

        if act == "clear":
            cleared = SHELL_STATE.clear_history()
            audit_log("terminal_history", {"action": act, "cleared": cleared}, "success")
            return f"Cleared {cleared} shell history entries."

        if act == "replay":
            entry = SHELL_STATE.get_history_entry(command_id=command_id, pattern=pattern)
            if not entry:
                err = "Error: No matching history command found to replay."
                audit_log("terminal_history", {"action": act, "command_id": command_id, "pattern": pattern}, "error", err)
                return err

            cmd = entry["command"]
            shell_kind = entry.get("shell", "bash")
            from tools.system_ops import powershell, run_bash

            replay_out = powershell(cmd) if shell_kind == "powershell" else run_bash(cmd)
            audit_log(
                "terminal_history",
                {"action": "replay", "replayed_id": entry["id"], "command": cmd},
                "success",
            )
            return f"[Replaying #{entry['id']}: $ {cmd}]\n{replay_out}"

        err = f"Error: Unknown action '{action}'. Valid actions: list, search, replay, clear."
        audit_log("terminal_history", {"action": action}, "error", err)
        return err
    except Exception as exc:
        audit_log("terminal_history", {"action": action}, "error", str(exc))
        return f"Error in terminal_history: {exc}"


@register_tool()
def process_manage(
    action: str = "list",
    pid: int = 0,
    name_filter: str = "",
    signal_name: str = "TERM",
    include_children: bool = True,
    wait_seconds: float = 2.0,
) -> str:
    """Inspect running processes/trees and reliably terminate processes or process groups."""
    act = (action or "list").strip().lower()
    try:
        if act == "list":
            procs = _collect_processes(name_filter=name_filter)
            from tools.system_ops import terminal_list

            term_summary = terminal_list()
            lines = [term_summary, "", f"### OS Processes ({len(procs)} matched):"]
            for p in procs[:60]:
                lines.append(
                    f"PID={p['pid']} PPID={p['ppid']} PGID={p['pgid']} "
                    f"STATE={p['state']} CPU={p['cpu']}% MEM={p['rss_kb']}KB TIME={p['etime']} CMD={p['args']}"
                )
            audit_log("process_manage", {"action": act, "count": len(procs)}, "success")
            return "\n".join(lines)

        if act == "inspect":
            if pid <= 0:
                return "Error: `pid` must be a positive integer for action='inspect'."
            info = _inspect_single_process(pid)
            audit_log("process_manage", {"action": act, "pid": pid}, "success")
            return info

        if act in ("terminate", "kill"):
            if pid <= 0:
                return "Error: `pid` must be a positive integer for process termination."
            if pid in (1, os.getpid(), os.getppid()):
                err = f"Error: Refusing to terminate protected PID {pid}."
                audit_log("process_manage", {"action": act, "pid": pid}, "error", err)
                return err
            sig_str = "KILL" if act == "kill" else signal_name.upper().removeprefix("SIG")
            summary = _terminate_process_tree(
                pid=pid,
                sig_name=sig_str,
                include_children=include_children,
                wait_seconds=max(0.1, min(float(wait_seconds), 15.0)),
            )
            audit_log("process_manage", {"action": act, "pid": pid, "signal": sig_str}, "success", summary)
            return summary

        err = f"Error: Unknown action '{action}'. Valid actions: list, inspect, terminate, kill."
        audit_log("process_manage", {"action": action}, "error", err)
        return err
    except Exception as exc:
        audit_log("process_manage", {"action": action, "pid": pid}, "error", str(exc))
        return f"Error in process_manage: {exc}"


def _is_ignored_env_key(key: str) -> bool:
    if not key or key in _EPHEMERAL_ENV_KEYS:
        return True
    if key.startswith(("BASH_", "__CIEL_", " saved_")):
        return True
    return not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", key)


def _collect_processes(name_filter: str = "") -> list[dict[str, Any]]:
    try:
        res = subprocess.run(
            ["ps", "-ww", "-eo", "pid=,ppid=,pgid=,stat=,pcpu=,rss=,etime=,args="],
            capture_output=True,
            text=True,
            timeout=5,
        )
        rows: list[dict[str, Any]] = []
        needle = name_filter.lower() if name_filter else ""
        try:
            rx = re.compile(name_filter, re.IGNORECASE) if name_filter else None
        except re.error:
            rx = None
        for line in (res.stdout or "").splitlines():
            parts = line.strip().split(None, 7)
            if len(parts) < 8:
                continue
            pid_s, ppid_s, pgid_s, state, cpu, rss, etime, args = parts
            if name_filter:
                matched = (needle in args.lower()) or bool(rx and rx.search(args))
                if not matched:
                    continue
            try:
                rows.append(
                    {
                        "pid": int(pid_s),
                        "ppid": int(ppid_s),
                        "pgid": int(pgid_s),
                        "state": state,
                        "cpu": cpu,
                        "rss_kb": int(rss),
                        "etime": etime,
                        "args": args,
                    }
                )
            except ValueError:
                continue
        return rows
    except Exception:
        return []


def _get_descendant_pids(root_pid: int) -> list[int]:
    procs = _collect_processes()
    children_map: dict[int, list[int]] = {}
    for p in procs:
        children_map.setdefault(p["ppid"], []).append(p["pid"])

    descendants: list[int] = []
    stack = list(children_map.get(root_pid, []))
    seen: set[int] = {root_pid}
    while stack:
        curr = stack.pop(0)
        if curr in seen:
            continue
        seen.add(curr)
        descendants.append(curr)
        stack.extend(children_map.get(curr, []))
    return descendants


def _inspect_single_process(pid: int) -> str:
    procs = _collect_processes()
    target = next((p for p in procs if p["pid"] == pid), None)
    if not target and not Path(f"/proc/{pid}").exists():
        return f"Process PID {pid} is not running."

    lines = [f"### Process Inspection: PID {pid}"]
    if target:
        lines.append(
            f"- Command: {target['args']}\n"
            f"- PPID: {target['ppid']} | PGID: {target['pgid']} | State: {target['state']}\n"
            f"- CPU: {target['cpu']}% | RSS: {target['rss_kb']} KB | Elapsed: {target['etime']}"
        )

    proc_dir = Path(f"/proc/{pid}")
    if proc_dir.is_dir():
        try:
            cwd_link = os.readlink(proc_dir / "cwd")
            lines.append(f"- CWD: {cwd_link}")
        except Exception:
            pass
        try:
            status_txt = (proc_dir / "status").read_text(encoding="utf-8", errors="replace")
            for sline in status_txt.splitlines():
                if sline.startswith(("Threads:", "VmPeak:", "VmRSS:")):
                    lines.append(f"- {sline.strip()}")
        except Exception:
            pass

    descendants = _get_descendant_pids(pid)
    if descendants:
        lines.append(f"- Child/Descendant PIDs ({len(descendants)}): {', '.join(map(str, descendants))}")
    else:
        lines.append("- Child/Descendant PIDs: none")

    try:
        ss_res = subprocess.run(
            ["ss", "-lptun"],
            capture_output=True,
            text=True,
            timeout=3,
        )
        matching_ports = [
            ln.strip()
            for ln in (ss_res.stdout or "").splitlines()
            if f"pid={pid}," in ln or any(f"pid={c}," in ln for c in descendants)
        ]
        if matching_ports:
            lines.append("- Listening Sockets:")
            for port_ln in matching_ports[:10]:
                lines.append(f"  {port_ln}")
    except Exception:
        pass

    return "\n".join(lines)


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        proc_stat = Path(f"/proc/{pid}/stat")
        if proc_stat.is_file():
            content = proc_stat.read_text(encoding="utf-8", errors="replace")
            if ") Z " in content:
                return False
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _terminate_process_tree(
    pid: int,
    sig_name: str = "TERM",
    include_children: bool = True,
    wait_seconds: float = 2.0,
) -> str:
    if not _pid_alive(pid):
        return f"Process PID {pid} is already stopped."

    sig = getattr(signal, f"SIG{sig_name}", signal.SIGTERM)
    targets: list[int] = []
    if include_children:
        # Terminate children deepest-first before parent
        targets.extend(reversed(_get_descendant_pids(pid)))
    targets.append(pid)

    signaled: list[int] = []
    for t_pid in targets:
        try:
            os.kill(t_pid, sig)
            signaled.append(t_pid)
        except ProcessLookupError:
            continue
        except Exception:
            continue

    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline:
        if not any(_pid_alive(t_pid) for t_pid in signaled):
            return (
                f"Terminated PID {pid} (and {len(signaled) - 1} child processes) "
                f"cleanly with SIG{sig_name}."
            )
        time.sleep(0.05)

    survivors = [t_pid for t_pid in signaled if _pid_alive(t_pid)]
    if survivors and sig != signal.SIGKILL:
        for s_pid in survivors:
            try:
                os.kill(s_pid, signal.SIGKILL)
            except Exception:
                pass
        time.sleep(0.05)

    still_alive = [t_pid for t_pid in signaled if _pid_alive(t_pid)]
    if still_alive:
        return f"Warning: Sent SIG{sig_name}+SIGKILL, but PIDs {still_alive} are still alive."
    return (
        f"Terminated PID {pid} (total {len(signaled)} process(es); "
        f"escalated to SIGKILL for {len(survivors)} process(es))."
    )

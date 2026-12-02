import datetime
import json
import os
import re
import shlex
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from tools.artifact_validation import validate_artifact_file
from tools.base import YOLO_HOME, audit_log, resolve_and_verify_path
from tools.database_ops import (
    add_background_task,
    get_background_job,
    list_background_jobs,
    update_background_task,
    upsert_background_job,
)
from tools.notification_ops import NOTIFICATIONS_FILE, push_notification
import tools.notification_ops as _notification_ops
from tools.registry import register_tool
from tools.terminal_control import SHELL_STATE, _pid_alive, _terminate_process_tree

JOBS_DIR = YOLO_HOME / "jobs"
VALID_JOB_KINDS = {
    "auto",
    "blender_render",
    "blender_build",
    "download",
    "install",
    "test_suite",
    "custom",
}
VALID_JOB_ACTIONS = {
    "start",
    "status",
    "list",
    "logs",
    "wait",
    "retry",
    "resume",
    "recover",
    "checkpoint",
    "cancel",
}


@register_tool()
def long_running_job(
    action: str = "list",
    job_id: str = "",
    command: str = "",
    name: str = "",
    kind: str = "auto",
    cwd: str = "",
    expected_artifacts: list[str] | None = None,
    max_retries: int = 2,
    checkpoint_data: dict[str, Any] | None = None,
    timeout_seconds: float = 30.0,
    notify: bool = True,
    user_id: int = 1,
) -> str:
    """Manage autonomous long-running jobs (Blender renders/builds, downloads, installs, test suites) with durable state, progress reporting, checkpointing, diagnostic retry, crash recovery, log summarization, artifact verification, and completion notifications."""
    act = (action or "list").strip().lower()
    if act not in VALID_JOB_ACTIONS:
        err = f"Error: Unknown action '{action}'. Valid actions: {', '.join(sorted(VALID_JOB_ACTIONS))}."
        audit_log("long_running_job", {"action": action}, "error", err)
        return err

    try:
        if act == "start":
            return JOB_MANAGER.start_job(
                command=command,
                name=name,
                kind=kind,
                cwd=cwd,
                expected_artifacts=expected_artifacts or [],
                max_retries=max_retries,
                checkpoint_data=checkpoint_data or {},
                notify=notify,
                user_id=user_id,
            )
        if act == "status":
            if not job_id.strip():
                return "Error: `job_id` is required for action='status'."
            return JOB_MANAGER.format_job_status(job_id.strip())
        if act == "list":
            return JOB_MANAGER.format_job_list(user_id=user_id)
        if act == "logs":
            if not job_id.strip():
                return "Error: `job_id` is required for action='logs'."
            return JOB_MANAGER.format_job_logs(job_id.strip())
        if act == "wait":
            if not job_id.strip():
                return "Error: `job_id` is required for action='wait'."
            return JOB_MANAGER.wait_for_job(job_id.strip(), timeout_seconds=timeout_seconds)
        if act in ("retry", "resume"):
            if not job_id.strip():
                return f"Error: `job_id` is required for action='{act}'."
            return JOB_MANAGER.retry_job(job_id.strip(), manual=True)
        if act == "recover":
            return JOB_MANAGER.recover_jobs(user_id=user_id)
        if act == "checkpoint":
            if not job_id.strip():
                return "Error: `job_id` is required for action='checkpoint'."
            return JOB_MANAGER.save_or_get_checkpoint(job_id.strip(), checkpoint_data)
        if act == "cancel":
            if not job_id.strip():
                return "Error: `job_id` is required for action='cancel'."
            return JOB_MANAGER.cancel_job(job_id.strip())
        return f"Error: Unsupported action '{act}'."
    except Exception as exc:
        audit_log("long_running_job", {"action": act, "job_id": job_id}, "error", str(exc))
        return f"Error in long_running_job ({act}): {exc}"


class LongRunningJobManager:
    """Orchestrates durable OS jobs with progress tracking, checkpoints, retries, crash recovery, and artifact checks."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._monitors: dict[str, threading.Thread] = {}

    def _job_dir(self, job_id: str) -> Path:
        return JOBS_DIR / job_id

    def start_job(
        self,
        command: str,
        name: str = "",
        kind: str = "auto",
        cwd: str = "",
        expected_artifacts: list[str] | None = None,
        max_retries: int = 2,
        checkpoint_data: dict[str, Any] | None = None,
        notify: bool = True,
        user_id: int = 1,
    ) -> str:
        if not isinstance(command, str) or not command.strip():
            return "Error: `command` must be a non-empty string."

        clean_kind = (kind or "auto").strip().lower()
        if clean_kind not in VALID_JOB_KINDS:
            return f"Error: `kind` must be one of {sorted(VALID_JOB_KINDS)}, got '{kind}'."
        if clean_kind == "auto":
            clean_kind = detect_job_kind(command)

        target_cwd = (
            str(resolve_and_verify_path(cwd, confirm_func=lambda *_: True))
            if cwd and cwd.strip()
            else SHELL_STATE.get_cwd()
        )
        job_id = f"job_{uuid.uuid4().hex[:8]}"
        job_dir = self._job_dir(job_id)
        job_dir.mkdir(parents=True, exist_ok=True)
        log_path = job_dir / "job.log"

        now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
        job_name = (name or "").strip() or f"{clean_kind}:{command.strip()[:48]}"
        initial_cp = dict(checkpoint_data or {})
        frame_bounds = _parse_blender_frame_range(command)
        if frame_bounds:
            initial_cp.setdefault("start_frame", frame_bounds[0])
            initial_cp.setdefault("end_frame", frame_bounds[1])
            initial_cp.setdefault("saved_frames", [])

        job_state: dict[str, Any] = {
            "job_id": job_id,
            "user_id": int(user_id),
            "name": job_name,
            "kind": clean_kind,
            "command": command.strip(),
            "active_command": command.strip(),
            "cwd": target_cwd,
            "env": dict(SHELL_STATE.env_overrides),
            "status": "running",
            "pid": None,
            "pgid": None,
            "exit_code": None,
            "attempt": 1,
            "max_retries": max(0, min(int(max_retries), 10)),
            "progress_pct": 0.0,
            "progress_stage": "initializing",
            "eta_seconds": None,
            "checkpoint": initial_cp,
            "expected_artifacts": [str(a) for a in (expected_artifacts or []) if str(a).strip()],
            "artifact_report": {},
            "diagnosis": [],
            "log_path": str(log_path),
            "log_summary": "Job initializing.",
            "notify_on_complete": bool(notify),
            "created_at": now_iso,
            "updated_at": now_iso,
            "started_at": now_iso,
            "completed_at": None,
        }

        try:
            add_background_task(job_id, int(user_id), f"[{clean_kind}] {job_name}")
        except Exception:
            pass

        self._launch_attempt(job_state)
        audit_log(
            "long_running_job",
            {"action": "start", "job_id": job_id, "kind": clean_kind, "name": job_name},
            "success",
        )
        return (
            f"Started durable background job `{job_id}` ({clean_kind}): **{job_name}**\n"
            f"- PID: `{job_state.get('pid')}` | CWD: `{target_cwd}`\n"
            f"- Log file: `{log_path}`\n"
            f"- Max retries: `{job_state['max_retries']}` | Expected artifacts: `{len(job_state['expected_artifacts'])}`"
        )

    def _launch_attempt(self, job_state: dict[str, Any]) -> None:
        job_id = job_state["job_id"]
        job_dir = self._job_dir(job_id)
        job_dir.mkdir(parents=True, exist_ok=True)

        log_path = Path(job_state["log_path"])
        exit_file = job_dir / "exit_code.txt"
        exit_file.unlink(missing_ok=True)

        active_cmd = _build_checkpoint_aware_command(
            base_command=job_state["command"],
            kind=job_state["kind"],
            checkpoint=job_state.get("checkpoint", {}),
            diagnosis_list=job_state.get("diagnosis", []),
        )
        job_state["active_command"] = active_cmd

        header = (
            f"\n=== [Attempt {job_state['attempt']}/{job_state['max_retries'] + 1}] "
            f"{datetime.datetime.now(datetime.timezone.utc).isoformat()} ===\n"
            f"$ {active_cmd}\n"
        )
        with log_path.open("a", encoding="utf-8") as lf:
            lf.write(header)

        runner_script = job_dir / "runner.sh"
        runner_script.write_text(
            "#!/usr/bin/env bash\n"
            f"cd {shlex.quote(job_state['cwd'])} || exit 1\n"
            f"{active_cmd}\n"
            "__rc=$?\n"
            f"printf '%s\\n' \"$__rc\" > {shlex.quote(str(exit_file))}\n"
            "exit $__rc\n",
            encoding="utf-8",
        )
        runner_script.chmod(0o755)

        exec_env = SHELL_STATE.build_env()
        exec_env.update(job_state.get("env", {}))

        log_fh = log_path.open("a", encoding="utf-8")
        proc = subprocess.Popen(
            ["bash", str(runner_script)],
            stdout=log_fh,
            stderr=subprocess.STDOUT,
            cwd=job_state["cwd"],
            env=exec_env,
            preexec_fn=os.setsid if hasattr(os, "setsid") else None,
            close_fds=True,
        )
        log_fh.close()

        job_state["pid"] = proc.pid
        job_state["pgid"] = proc.pid
        job_state["status"] = "running"
        job_state["exit_code"] = None
        job_state["started_at"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
        self._persist_job(job_state)
        self._ensure_monitor_thread(job_id, proc)

    def _ensure_monitor_thread(
        self, job_id: str, proc: subprocess.Popen | None = None
    ) -> None:
        with self._lock:
            existing = self._monitors.get(job_id)
            if existing and existing.is_alive():
                return
            t = threading.Thread(
                target=self._monitor_loop,
                args=(job_id, proc),
                daemon=True,
                name=f"job-monitor-{job_id}",
            )
            self._monitors[job_id] = t
            t.start()

    def _monitor_loop(
        self, job_id: str, proc: subprocess.Popen | None = None
    ) -> None:
        job_dir = self._job_dir(job_id)
        exit_file = job_dir / "exit_code.txt"
        t0 = time.monotonic()

        while True:
            state = self.load_job(job_id)
            if not state or state["status"] in ("cancelled", "completed", "failed"):
                break

            self._refresh_progress_and_checkpoints(state, elapsed_s=max(0.01, time.monotonic() - t0))

            pid = state.get("pid")
            proc_done = (proc is not None and proc.poll() is not None) or (
                proc is None and (not pid or not _pid_alive(int(pid)))
            )
            if proc_done or exit_file.is_file():
                # Give filesystem a brief moment to flush final log lines & exit_code.txt
                time.sleep(0.05)
                self._refresh_progress_and_checkpoints(state, elapsed_s=max(0.01, time.monotonic() - t0))
                rc = _read_exit_code(exit_file, proc)
                should_continue = self._handle_process_exit(state, rc)
                if not should_continue:
                    break
                # Relaunched retry attempt; reset proc handle so new PID is tracked
                proc = None
                t0 = time.monotonic()

            time.sleep(0.1)

        with self._lock:
            self._monitors.pop(job_id, None)

    def _refresh_progress_and_checkpoints(
        self, state: dict[str, Any], elapsed_s: float = 0.0
    ) -> None:
        log_path = Path(state.get("log_path", ""))
        log_text = (
            log_path.read_text(encoding="utf-8", errors="replace")
            if log_path.is_file()
            else ""
        )
        progress_info = parse_job_progress(
            log_text=log_text,
            kind=state["kind"],
            command=state.get("active_command") or state["command"],
            cwd=state["cwd"],
            checkpoint=state.get("checkpoint", {}),
            elapsed_seconds=elapsed_s,
        )
        state["progress_pct"] = progress_info["progress_pct"]
        state["progress_stage"] = progress_info["stage"]
        state["eta_seconds"] = progress_info["eta_seconds"]

        # Merge automatic checkpoint updates
        cp = dict(state.get("checkpoint", {}))
        if progress_info.get("checkpoint_updates"):
            cp.update(progress_info["checkpoint_updates"])
            state["checkpoint"] = cp

        state["log_summary"] = summarize_job_log(log_text, state["kind"], state)
        self._persist_job(state)

    def _handle_process_exit(self, state: dict[str, Any], exit_code: int | None) -> bool:
        """Process job exit; return True if a retry was launched and monitoring should continue."""
        log_path = Path(state.get("log_path", ""))
        log_text = (
            log_path.read_text(encoding="utf-8", errors="replace")
            if log_path.is_file()
            else ""
        )

        # If exit_code is 0, verify expected & auto-discovered artifacts
        if exit_code == 0:
            artifact_report = self._verify_job_artifacts(state, log_text)
            state["artifact_report"] = artifact_report
            state["artifact_reports"] = list(artifact_report.get("reports", {}).values())
            if artifact_report["all_valid"]:
                state["exit_code"] = 0
                state["status"] = "completed"
                state["progress_pct"] = 100.0
                state["progress_stage"] = "completed"
                state["eta_seconds"] = 0.0
                state["completed_at"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
                state["log_summary"] = summarize_job_log(log_text, state["kind"], state)
                self._notify_job_outcome(state)
                self._persist_job(state)
                return False

            # Exit code was 0, but an expected artifact was missing or corrupt!
            diag = {
                "attempt": state["attempt"],
                "exit_code": 0,
                "category": "artifact_verification_failure",
                "is_retryable": True,
                "root_cause": f"Process exited 0, but artifact verification failed: {artifact_report['summary']}",
                "evidence_lines": artifact_report.get("failed_items", []),
                "recommended_adjustment": "Re-run generation/render for missing or corrupted output files.",
                "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            }
        else:
            diag = diagnose_job_failure(
                log_text=log_text,
                exit_code=exit_code,
                kind=state["kind"],
                command=state.get("active_command") or state["command"],
                attempt=state["attempt"],
            )

        diagnoses = list(state.get("diagnosis", []))
        diagnoses.append(diag)
        state["diagnosis"] = diagnoses
        state["exit_code"] = exit_code

        if state["attempt"] <= state["max_retries"] and diag.get("is_retryable", True):
            state["status"] = "retrying"
            state["progress_stage"] = f"retrying (attempt {state['attempt'] + 1} after {diag['category']})"
            state["attempt"] = int(state["attempt"]) + 1
            self._persist_job(state)
            time.sleep(min(1.0, 0.15 * state["attempt"]))
            self._launch_attempt(state)
            return True

        state["status"] = "failed"
        state["progress_stage"] = f"failed ({diag['category']})"
        state["completed_at"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
        state["log_summary"] = summarize_job_log(log_text, state["kind"], state)
        self._notify_job_outcome(state)
        self._persist_job(state)
        return False

    def _verify_job_artifacts(
        self, state: dict[str, Any], log_text: str
    ) -> dict[str, Any]:
        candidates: list[str] = list(state.get("expected_artifacts", []))
        for saved in state.get("checkpoint", {}).get("saved_frames", []):
            if saved not in candidates:
                candidates.append(saved)
        for m in re.finditer(r"Saved:\s*'([^']+)'", log_text):
            p_str = m.group(1).strip()
            if p_str and p_str not in candidates:
                candidates.append(p_str)

        if not candidates:
            return {
                "checked_count": 0,
                "all_valid": True,
                "summary": "No target artifacts specified.",
                "reports": {},
                "failed_items": [],
            }

        reports: dict[str, Any] = {}
        failed_items: list[str] = []
        base_cwd = Path(state.get("cwd") or os.getcwd())
        for raw_item in candidates:
            item_path = Path(raw_item).expanduser()
            if not item_path.is_absolute():
                item_path = (base_cwd / item_path).resolve()
            rep = validate_artifact_file(
                item_path,
                check_reopen=False,  # fast structural/render verification inside job loop
                confirm_func=lambda *_: True,
            )
            reports[str(raw_item)] = {
                "valid": rep["valid"],
                "size_bytes": rep["size_bytes"],
                "detected_format": rep["detected_format"],
                "errors": rep["errors"],
            }
            if not rep["valid"]:
                failed_items.append(f"{raw_item}: {'; '.join(rep['errors'])}")

        all_valid = len(failed_items) == 0
        summary = (
            f"Verified {len(candidates)}/{len(candidates)} artifact(s) successfully."
            if all_valid
            else f"{len(failed_items)}/{len(candidates)} artifact(s) failed validation: {'; '.join(failed_items)}"
        )
        return {
            "checked_count": len(candidates),
            "all_valid": all_valid,
            "summary": summary,
            "reports": reports,
            "failed_items": failed_items,
        }

    def _notify_job_outcome(self, state: dict[str, Any]) -> None:
        job_id = state["job_id"]
        status = state["status"]
        summary_line = (
            f"Job {job_id} ({state['name']}) {status} "
            f"[progress={state['progress_pct']:.1f}%, attempts={state['attempt']}]."
        )
        try:
            update_background_task(job_id, status, state.get("log_summary") or summary_line)
        except Exception:
            pass

        if state.get("notify_on_complete", state.get("notify", True)):
            urgency = "normal" if status == "completed" else "critical"
            _notification_ops.NOTIFICATIONS_FILE = NOTIFICATIONS_FILE
            push_notification(
                message=summary_line,
                title=f"Ciel Job {status.upper()}",
                urgency=urgency,
            )

    def _persist_job(self, state: dict[str, Any]) -> None:
        job_id = state["job_id"]
        state["updated_at"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
        job_dir = self._job_dir(job_id)
        job_dir.mkdir(parents=True, exist_ok=True)
        try:
            state_file = job_dir / "state.json"
            tmp_file = job_dir / "state.json.tmp"
            tmp_file.write_text(json.dumps(state, indent=2), encoding="utf-8")
            tmp_file.replace(state_file)
            cp_file = job_dir / "checkpoint.json"
            cp_file.write_text(json.dumps(state.get("checkpoint", {}), indent=2), encoding="utf-8")
        except Exception:
            pass
        try:
            upsert_background_job(state)
        except Exception:
            pass

    _persist_state = _persist_job

    def load_job(self, job_id: str) -> dict[str, Any] | None:
        state_file = self._job_dir(job_id) / "state.json"
        if state_file.is_file():
            try:
                return json.loads(state_file.read_text(encoding="utf-8"))
            except Exception:
                pass
        return get_background_job(job_id)

    def wait_for_job(self, job_id: str, timeout_seconds: float = 30.0) -> str:
        deadline = time.monotonic() + max(0.1, min(float(timeout_seconds), 600.0))
        while time.monotonic() < deadline:
            state = self.load_job(job_id)
            if not state:
                return f"Error: Job `{job_id}` not found."
            if state["status"] in ("completed", "failed", "cancelled"):
                return self.format_job_status(job_id)
            # If job is running but has no monitor thread in this process, trigger recovery check
            with self._lock:
                mon = self._monitors.get(job_id)
            if not mon or not mon.is_alive():
                self.recover_jobs(target_job_id=job_id)
            time.sleep(0.1)
        return self.format_job_status(job_id)

    def retry_job(self, job_id: str, manual: bool = True) -> str:
        state = self.load_job(job_id)
        if not state:
            return f"Error: Job `{job_id}` not found."
        pid = state.get("pid")
        if state["status"] == "running" and pid and _pid_alive(int(pid)):
            return f"Job `{job_id}` is already running (PID {pid})."

        if manual:
            state["max_retries"] = max(int(state.get("max_retries", 2)), int(state.get("attempt", 1)))
        state["attempt"] = int(state.get("attempt", 1)) + 1
        state["completed_at"] = None
        self._launch_attempt(state)
        audit_log("long_running_job", {"action": "retry", "job_id": job_id, "attempt": state["attempt"]}, "success")
        return (
            f"Resumed/retried job `{job_id}` (attempt {state['attempt']}) from checkpoint.\n"
            f"- Command: `{state.get('active_command', state['command'])}`\n"
            f"- New PID: `{state.get('pid')}`"
        )

    def recover_jobs(self, user_id: int = 1, target_job_id: str = "") -> str:
        """Scan disk and SQLite for interrupted/orphaned jobs and recover or resume them."""
        candidate_ids: set[str] = set()
        if target_job_id:
            candidate_ids.add(target_job_id)
        else:
            if JOBS_DIR.is_dir():
                for child in JOBS_DIR.iterdir():
                    if child.is_dir() and (child / "state.json").is_file():
                        candidate_ids.add(child.name)
            for row in list_background_jobs(user_id=user_id, limit=50):
                candidate_ids.add(row["job_id"])

        actions_taken: list[str] = []
        for jid in sorted(candidate_ids):
            state = self.load_job(jid)
            if not state or state.get("status") not in ("running", "retrying"):
                continue

            with self._lock:
                mon = self._monitors.get(jid)
                if mon and mon.is_alive():
                    continue

            pid = state.get("pid")
            job_dir = self._job_dir(jid)
            exit_file = job_dir / "exit_code.txt"

            if pid and _pid_alive(int(pid)) and not exit_file.is_file():
                self._ensure_monitor_thread(jid, None)
                actions_taken.append(f"`{jid}`: Re-attached live process (PID {pid}).")
                continue

            # Process is no longer running
            self._refresh_progress_and_checkpoints(state, elapsed_s=1.0)
            if exit_file.is_file():
                rc = _read_exit_code(exit_file, None)
                restarted = self._handle_process_exit(state, rc)
                if restarted:
                    actions_taken.append(f"`{jid}`: Exited with code {rc}; auto-retried from checkpoint (attempt {state['attempt']}).")
                else:
                    actions_taken.append(f"`{jid}`: Finalized from exit_code={rc} -> status={state['status']}.")
            else:
                # Hard crash (process died without writing exit_code.txt)
                restarted = self._handle_process_exit(state, -9)
                if restarted:
                    actions_taken.append(
                        f"`{jid}`: Recovered from unexpected crash; resumed from checkpoint `{json.dumps(state.get('checkpoint', {}))}` (attempt {state['attempt']})."
                    )
                else:
                    actions_taken.append(f"`{jid}`: Marked failed after unexpected crash (retries exhausted).")

        audit_log("long_running_job", {"action": "recover", "recovered_count": len(actions_taken)}, "success")
        if not actions_taken:
            return "Crash recovery scan complete: no orphaned or interrupted jobs required recovery."
        return "### Crash Recovery Report:\n" + "\n".join(f"- {item}" for item in actions_taken)

    def save_or_get_checkpoint(
        self, job_id: str, checkpoint_data: dict[str, Any] | None
    ) -> str:
        state = self.load_job(job_id)
        if not state:
            return f"Error: Job `{job_id}` not found."
        cp = dict(state.get("checkpoint", {}))
        if checkpoint_data:
            cp.update(checkpoint_data)
            state["checkpoint"] = cp
            self._persist_job(state)
            return f"Updated checkpoint for `{job_id}`:\n```json\n{json.dumps(cp, indent=2)}\n```"
        return f"Current checkpoint for `{job_id}`:\n```json\n{json.dumps(cp, indent=2)}\n```"

    def cancel_job(self, job_id: str) -> str:
        state = self.load_job(job_id)
        if not state:
            return f"Error: Job `{job_id}` not found."
        pid = state.get("pid")
        term_msg = "No active process."
        if pid and _pid_alive(int(pid)):
            term_msg = _terminate_process_tree(int(pid), sig_name="TERM", include_children=True, wait_seconds=2.0)
        state["status"] = "cancelled"
        state["progress_stage"] = "cancelled by user"
        state["completed_at"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
        self._persist_job(state)
        try:
            update_background_task(job_id, "cancelled", "Cancelled by user.")
        except Exception:
            pass
        return f"Cancelled job `{job_id}` ({state['name']}). {term_msg}"

    def format_job_status(self, job_id: str) -> str:
        state = self.load_job(job_id)
        if not state:
            return f"Error: Job `{job_id}` not found."
        if state["status"] in ("running", "retrying"):
            self._refresh_progress_and_checkpoints(state)

        eta_str = f"{state['eta_seconds']:.1f}s" if state.get("eta_seconds") is not None else "N/A"
        lines = [
            f"### Job Status: `{state['job_id']}` — **{state['name']}**",
            f"- **Status**: `{state['status']}` | **Kind**: `{state['kind']}` | **Attempt**: `{state['attempt']}` (`{state['attempt']}/{state['max_retries'] + 1}`)",
            f"- **Progress**: `{state['progress_pct']:.1f}%` ({state.get('progress_stage') or 'n/a'}) | **ETA**: `{eta_str}`",
            f"- **PID**: `{state.get('pid')}` | **Exit Code**: `{state.get('exit_code')}` | **CWD**: `{state.get('cwd')}`",
            f"- **Active Command**: `{state.get('active_command') or state['command']}`",
            f"- **Checkpoint**: `{json.dumps(state.get('checkpoint', {}))}`",
        ]
        if state.get("diagnosis"):
            last_diag = state["diagnosis"][-1]
            lines.append(
                f"- **Latest Diagnosis**: [{last_diag.get('category')}] {last_diag.get('root_cause')} "
                f"(Adjustment: {last_diag.get('recommended_adjustment')})"
            )
        if state.get("artifact_report") and state["artifact_report"].get("checked_count", 0) > 0:
            lines.append(f"- **Artifact Verification**: {state['artifact_report'].get('summary')}")
        if state.get("log_summary"):
            lines.append(f"\n#### Log Summary\n{state['log_summary']}")
        return "\n".join(lines)

    def format_job_list(self, user_id: int = 1, limit: int = 20) -> str:
        jobs = list_background_jobs(user_id=user_id, limit=limit)
        if not jobs and JOBS_DIR.is_dir():
            for child in sorted(JOBS_DIR.iterdir(), reverse=True)[:limit]:
                if (child / "state.json").is_file():
                    loaded = self.load_job(child.name)
                    if loaded:
                        jobs.append(loaded)
        if not jobs:
            return "No durable long-running jobs found."

        lines = [f"### Durable Background Jobs ({len(jobs)} shown):"]
        for j in jobs:
            lines.append(
                f"- `{j['job_id']}` [{j['status']}] ({j['kind']}) "
                f"**{j['name']}** — `{j['progress_pct']:.1f}%` ({j.get('progress_stage', '')}) "
                f"[attempt {j['attempt']}/{j['max_retries'] + 1}]"
            )
        return "\n".join(lines)

    def format_job_logs(self, job_id: str) -> str:
        state = self.load_job(job_id)
        if not state:
            return f"Error: Job `{job_id}` not found."
        log_path = Path(state.get("log_path", ""))
        log_text = (
            log_path.read_text(encoding="utf-8", errors="replace")
            if log_path.is_file()
            else ""
        )
        summary = summarize_job_log(log_text, state["kind"], state)
        return f"### Job Log Summary: `{job_id}`\n{summary}"


JOB_MANAGER = LongRunningJobManager()


# ─────────────────────────────────────────────────────────────────────────────
# Domain-Specific Progress Parsers, Failure Diagnosis & Log Summarization
# ─────────────────────────────────────────────────────────────────────────────


def detect_job_kind(command: str) -> str:
    low = command.lower()
    if "blender" in low and any(flag in low for flag in (" -a", " -f ", "--render-", "-o ")):
        return "blender_render"
    if any(tok in low for tok in ("cmake", "ninja", "make ", "cargo build", "npm run build", "g++", "gcc")):
        return "blender_build"
    if any(tok in low for tok in ("curl ", "wget ", "aria2c ")):
        return "download"
    if any(tok in low for tok in ("pip install", "npm install", "pnpm install", "apt-get install", "apt install", "cargo install")):
        return "install"
    if any(tok in low for tok in ("pytest", "unittest", "ctest", "npm test", "cargo test")):
        return "test_suite"
    return "custom"


def _parse_blender_frame_range(command: str) -> tuple[int, int] | None:
    m_start = re.search(r"(?:^|\s)(?:-s|--frame-start)\s+(\d+)", command)
    m_end = re.search(r"(?:^|\s)(?:-e|--frame-end)\s+(\d+)", command)
    if m_start and m_end:
        return int(m_start.group(1)), int(m_end.group(1))
    m_single = re.search(r"(?:^|\s)(?:-f|--render-frame)\s+(\d+)", command)
    if m_single:
        f_num = int(m_single.group(1))
        return f_num, f_num
    return None


def _normalize_log_lines(log_text: str | list[str]) -> list[str]:
    if isinstance(log_text, list):
        raw_lines = [str(item) for item in log_text]
    else:
        raw_lines = (log_text or "").splitlines()
    cleaned: list[str] = []
    for raw_line in raw_lines:
        if "\r" in raw_line:
            segs = [s.strip() for s in raw_line.split("\r") if s.strip()]
            line = segs[-1] if segs else ""
        else:
            line = raw_line.strip()
        if line:
            cleaned.append(line)
    return cleaned


def parse_job_progress(
    log_text: str | list[str],
    kind: str | list[str],
    command: str = "",
    cwd: str | dict[str, Any] = "",
    checkpoint: dict[str, Any] | None = None,
    elapsed_seconds: float = 0.0,
) -> dict[str, Any]:
    # Support both (log_text, kind, command, ...) and (kind, log_lines, command, checkpoint)
    if isinstance(log_text, str) and log_text in VALID_JOB_KINDS and (isinstance(kind, list) or "\n" in str(kind) or not (isinstance(kind, str) and kind in VALID_JOB_KINDS)):
        actual_kind = log_text
        actual_log = kind
    else:
        actual_kind = str(kind)
        actual_log = log_text

    if isinstance(cwd, dict) and checkpoint is None:
        checkpoint = cwd
        cwd = ""

    lines = _normalize_log_lines(actual_log)
    kind = actual_kind
    cp = dict(checkpoint or {})
    cp_updates: dict[str, Any] = {}
    pct = float(cp.get("progress_pct", 0.0))
    stage = "running"

    if kind == "blender_render":
        bounds = _parse_blender_frame_range(command)
        start_f = int(cp.get("start_frame", bounds[0] if bounds else 1))
        end_f = int(cp.get("end_frame", bounds[1] if bounds else start_f))
        total_frames = max(1, end_f - start_f + 1)

        saved_frames: list[str] = list(cp.get("saved_frames", []))
        last_completed_frame = cp.get("last_completed_frame")
        current_frame = start_f
        sample_frac = 0.0

        for ln in lines:
            m_fra = re.search(r"\bFra:(\d+)\b", ln)
            if m_fra:
                current_frame = int(m_fra.group(1))
            m_samp = re.search(r"(?:Sample|Rendered|Tile)\s+(\d+)/(\d+)", ln, flags=re.IGNORECASE)
            if m_samp and int(m_samp.group(2)) > 0:
                sample_frac = min(1.0, int(m_samp.group(1)) / float(m_samp.group(2)))
                stage = f"Frame {current_frame} ({m_samp.group(1)}/{m_samp.group(2)} samples)"
            m_saved = re.search(r"Saved:\s*'([^']+)'", ln)
            if m_saved:
                saved_path = m_saved.group(1).strip()
                if saved_path not in saved_frames:
                    saved_frames.append(saved_path)
                m_fnum = re.search(r"(\d+)\.[a-zA-Z0-9]+$", Path(saved_path).name)
                last_completed_frame = int(m_fnum.group(1)) if m_fnum else current_frame
                sample_frac = 1.0
                stage = f"Saved frame {last_completed_frame} ({Path(saved_path).name})"

        if saved_frames:
            cp_updates["saved_frames"] = saved_frames
            cp_updates["last_saved_output"] = saved_frames[-1]
        if last_completed_frame is not None:
            cp_updates["last_completed_frame"] = last_completed_frame

        done_count = (
            max(0, last_completed_frame - start_f + 1)
            if last_completed_frame is not None
            else max(0, current_frame - start_f)
        )
        in_flight = 0.0 if (last_completed_frame == current_frame and sample_frac == 1.0) else sample_frac
        pct = min(99.9, ((done_count + in_flight) / float(total_frames)) * 100.0)
        if last_completed_frame is not None and last_completed_frame >= end_f:
            pct = 100.0

    elif kind == "blender_build":
        for ln in lines:
            m_ninja = re.search(r"\[(\d+)/(\d+)\]\s*(.*)", ln)
            if m_ninja and int(m_ninja.group(2)) > 0:
                cur, tot = int(m_ninja.group(1)), int(m_ninja.group(2))
                pct = min(99.9, (cur / float(tot)) * 100.0)
                stage = f"Build step {cur}/{tot}: {m_ninja.group(3)[:60]}"
                cp_updates["build_step"] = f"{cur}/{tot}"
                continue
            m_cmake = re.search(r"\[\s*(\d+(?:\.\d+)?)%\]\s*(.*)", ln)
            if m_cmake:
                pct = min(99.9, float(m_cmake.group(1)))
                stage = m_cmake.group(2)[:60] or f"Build {pct:.0f}%"

    elif kind == "download":
        for ln in lines:
            m_pct = re.search(r"(\d+(?:\.\d+)?)%", ln)
            if m_pct:
                val = float(m_pct.group(1))
                if 0.0 <= val <= 100.0:
                    pct = val
                    stage = f"Downloading ({pct:.1f}%)"
        # Check target output file size on disk if specified via -o or -O
        m_out = re.search(r"(?:^|\s)(?:-o|-O)\s+([^\s]+)", command)
        if m_out:
            out_file = Path(m_out.group(1).strip("\"'"))
            if not out_file.is_absolute() and cwd:
                out_file = Path(cwd) / out_file
            if out_file.is_file():
                cp_updates["downloaded_bytes"] = out_file.stat().st_size
                cp_updates["download_target"] = str(out_file)

    elif kind == "install":
        stage_weights = [
            ("collecting", 20.0),
            ("downloading", 45.0),
            ("building wheel", 70.0),
            ("installing collected", 88.0),
            ("added ", 90.0),
            ("successfully installed", 100.0),
        ]
        for ln in lines:
            low = ln.lower()
            for token, weight in stage_weights:
                if token in low:
                    pct = max(pct, weight)
                    stage = ln[:70]

    elif kind == "test_suite":
        passed = 0
        failed = 0
        for ln in lines:
            m_pct = re.search(r"\[\s*(\d+)%\]", ln)
            if m_pct:
                pct = float(m_pct.group(1))
                stage = f"Running tests ({pct:.0f}%)"
            if " PASSED" in ln or ln.startswith("PASSED "):
                passed += 1
            if " FAILED" in ln or ln.startswith("FAILED "):
                failed += 1
            m_sum = re.search(r"(\d+)\s+passed", ln)
            if m_sum:
                passed = max(passed, int(m_sum.group(1)))
                pct = 100.0
                stage = ln[:70]
        if passed or failed:
            cp_updates["tests_passed"] = passed
            cp_updates["tests_failed"] = failed

    else:
        for ln in lines:
            m_prog = re.search(r"(?:PROGRESS[:\s]+|\[)\s*(\d+(?:\.\d+)?)%", ln, flags=re.IGNORECASE)
            if m_prog:
                pct = min(100.0, float(m_prog.group(1)))
                stage = ln[:70]
            m_step = re.search(r"\bstep\s+(\d+)\s*(?:/|of)\s*(\d+)", ln, flags=re.IGNORECASE)
            if m_step and int(m_step.group(2)) > 0:
                pct = min(99.9, (int(m_step.group(1)) / float(m_step.group(2))) * 100.0)
                stage = ln[:70]

    eta_seconds: float | None = None
    if 0.5 < pct < 100.0 and elapsed_seconds > 0.05:
        eta_seconds = round(elapsed_seconds * ((100.0 - pct) / pct), 2)

    return {
        "progress_pct": round(pct, 1),
        "stage": stage,
        "eta_seconds": eta_seconds,
        "checkpoint_updates": cp_updates,
    }


def diagnose_job_failure(
    log_text: str | list[str],
    exit_code: int | None,
    kind: str | list[str] = "custom",
    command: str = "",
    attempt: int = 1,
) -> dict[str, Any]:
    """Classify job failure cause, extract evidence lines, and determine retry adjustment."""
    if isinstance(log_text, str) and log_text in VALID_JOB_KINDS and (isinstance(kind, list) or not (isinstance(kind, str) and kind in VALID_JOB_KINDS)):
        actual_kind = log_text
        actual_log = kind
    else:
        actual_kind = str(kind)
        actual_log = log_text

    lines = _normalize_log_lines(actual_log)
    kind = actual_kind
    error_lines = [
        ln
        for ln in lines
        if any(
            k in ln.lower()
            for k in ("error", "exception", "traceback", "failed", "fatal", "segmentation fault", "out of memory", "killed")
        )
    ][-8:]

    joined_low = "\n".join(lines[-80:]).lower()
    category = "unknown_failure"
    is_retryable = True
    root_cause = f"Process exited with code {exit_code}."
    adjustment = "Retry from latest checkpoint."

    if exit_code in (-9, 137) or "out of memory" in joined_low or "cuda error: out of memory" in joined_low or "optix_error" in joined_low:
        category = "oom_or_gpu"
        is_retryable = True
        root_cause = "Out-of-memory or GPU device exhaustion (SIGKILL/CUDA/OptiX)."
        adjustment = "Reduce thread count (`-t 2` / `-j2`) and resume from last completed frame/step."
    elif exit_code in (-11, 139) or "segmentation fault" in joined_low or "sigsegv" in joined_low:
        category = "segmentation_fault"
        is_retryable = True
        root_cause = "Process crashed with segmentation fault (SIGSEGV)."
        adjustment = "Resume from next frame/checkpoint in factory-startup mode."
    elif any(
        tok in joined_low
        for tok in ("connection reset", "timed out", "temporary failure in name resolution", "502 bad gateway", "503 service unavailable", "504 gateway", "tls handshake", "network is unreachable")
    ):
        category = "network_transient"
        is_retryable = True
        root_cause = "Transient network/HTTP connectivity failure."
        adjustment = "Retry with exponential backoff and partial-download resume flag (`-C -` / `-c`)."
    elif any(tok in joined_low for tok in ("resource temporarily unavailable", "database is locked", "lock file", "ninja: error: rebuilding")):
        category = "build_concurrency_or_lock"
        is_retryable = True
        root_cause = "Concurrent build lock contention or transient resource exhaustion."
        adjustment = "Retry build with bounded concurrency (`-j2`)."
    elif any(tok in joined_low for tok in ("modulenotfounderror", "importerror", "command not found", "no such file or directory")):
        category = "missing_dependency_or_path"
        is_retryable = True
        root_cause = "Missing module, binary, or input file path."
        adjustment = "Verify working directory, virtual environment, and input paths."
    elif any(tok in joined_low for tok in ("syntaxerror", "indentationerror", "unrecognized arguments")):
        category = "syntax_or_config_error"
        is_retryable = False
        root_cause = "Syntax error or invalid CLI flag in command."
        adjustment = "Fix syntax or command-line arguments before re-running."

    return {
        "attempt": attempt,
        "exit_code": exit_code,
        "category": category,
        "is_retryable": is_retryable,
        "recoverable": is_retryable,
        "root_cause": root_cause,
        "evidence_lines": error_lines or lines[-5:],
        "recommended_adjustment": adjustment,
        "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat(),
    }


def _build_checkpoint_aware_command(
    base_command: str,
    kind: str,
    checkpoint: dict[str, Any],
    diagnosis_list: list[dict[str, Any]],
) -> str:
    cmd = base_command.strip()

    # 1. Blender render checkpoint resume: update `-s <start>` to `-s <last_completed_frame + 1>`
    if kind == "blender_render":
        last_frame = checkpoint.get("last_completed_frame")
        end_frame = checkpoint.get("end_frame")
        if isinstance(last_frame, int) and (end_frame is None or last_frame < int(end_frame)):
            next_frame = last_frame + 1
            if re.search(r"(?:^|\s)-s\s+\d+", cmd):
                cmd = re.sub(r"((?:^|\s)-s\s+)\d+", rf"\g<1>{next_frame}", cmd, count=1)
            elif re.search(r"(?:^|\s)--frame-start\s+\d+", cmd):
                cmd = re.sub(r"((?:^|\s)--frame-start\s+)\d+", rf"\g<1>{next_frame}", cmd, count=1)

        if any(d.get("category") == "oom_or_gpu" for d in diagnosis_list) and " -t " not in cmd:
            cmd += " -t 2"

    # 2. Download resume: add `-C -` for curl or `-c` for wget on retry
    elif kind == "download" and diagnosis_list:
        if cmd.startswith("curl ") and " -C " not in cmd:
            cmd = "curl -C - " + cmd[len("curl ") :]
        elif cmd.startswith("wget ") and " -c " not in cmd:
            cmd = "wget -c " + cmd[len("wget ") :]

    return cmd


def summarize_job_log(
    log_text: str,
    kind: str,
    state: dict[str, Any] | None = None,
) -> str:
    """Summarize raw job logs by removing progress spam and extracting milestones, warnings, and errors."""
    lines = _normalize_log_lines(log_text)
    if not lines:
        return "No log output captured yet."

    # Filter out repetitive progress-bar lines while keeping milestones, warnings, errors, and final lines
    milestones: list[str] = []
    warnings: list[str] = []
    errors: list[str] = []
    seen_warnings: set[str] = set()
    seen_errors: set[str] = set()

    for ln in lines:
        low = ln.lower()
        if ln.startswith("=== [Attempt"):
            milestones.append(ln)
            continue
        if any(k in low for k in ("saved:", "successfully", "completed", "passed", "built target", "linking")):
            if ln not in milestones:
                milestones.append(ln)
        if "warning" in low or "warn:" in low:
            if ln not in seen_warnings:
                seen_warnings.add(ln)
                warnings.append(ln)
        if any(k in low for k in ("error", "exception", "traceback", "failed", "fatal", "segmentation fault")):
            if ln not in seen_errors:
                seen_errors.add(ln)
                errors.append(ln)

    out: list[str] = []
    if state:
        out.append(
            f"- **Stage**: `{state.get('progress_stage', 'running')}` "
            f"(`{state.get('progress_pct', 0.0):.1f}%`, {len(lines)} log lines)"
        )
    if milestones:
        out.append("- **Key Milestones**:\n" + "\n".join(f"  - {m}" for m in milestones[-6:]))
    if warnings:
        out.append(f"- **Warnings ({len(warnings)} unique)**:\n" + "\n".join(f"  - {w}" for w in warnings[:5]))
    if errors:
        out.append(f"- **Errors ({len(errors)} unique)**:\n" + "\n".join(f"  - {e}" for e in errors[-8:]))

    tail = "\n".join(f"  {ln}" for ln in lines[-6:])
    out.append(f"- **Recent Output Tail**:\n{tail}")
    return "\n".join(out)


def _read_exit_code(exit_file: Path, proc: subprocess.Popen | None) -> int | None:
    if exit_file.is_file():
        try:
            raw = exit_file.read_text(encoding="utf-8", errors="replace").strip()
            if raw:
                return int(raw.splitlines()[-1].strip())
        except Exception:
            pass
    if proc is not None and proc.poll() is not None:
        return int(proc.returncode)
    return None

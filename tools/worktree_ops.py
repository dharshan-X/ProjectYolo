import os
import secrets
import subprocess
from pathlib import Path
from typing import Optional

from tools.base import audit_log, YOLO_HOME
from tools.registry import register_tool

# Track the active worktree session for the running Python process
_active_worktree_session: Optional[dict] = None


def _run_git_cmd(*args: str, cwd: Optional[str] = None) -> tuple[int, str, str]:
    """Execute a git command safely in a specific working directory."""
    cmd = ["git"] + list(args)
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=30,
            cwd=cwd or os.getcwd(),
        )
        return proc.returncode, proc.stdout.strip(), proc.stderr.strip()
    except Exception as exc:
        return -1, "", str(exc)


@register_tool()
def enter_worktree(name: Optional[str] = None, path: Optional[str] = None) -> str:
    """Enter an isolated git worktree branch for safe feature development or experimentation.
    
    Creates a new isolated branch and directory in `.yolo/worktrees/<name>`, switching
    the current working directory into it, or enters an existing registered worktree.
    """
    global _active_worktree_session

    if _active_worktree_session is not None:
        return (
            f"Already inside an active worktree session at "
            f"'{_active_worktree_session['path']}'. Call exit_worktree before entering another."
        )

    # 1. Verify git repository
    rc, stdout, stderr = _run_git_cmd("rev-parse", "--is-inside-work-tree")
    if rc != 0:
        err = "Error: Cannot enter worktree; not inside a git repository."
        audit_log("enter_worktree", {"name": name, "path": path}, "error", err)
        return err

    # 2. Get repository root
    rc, root, stderr = _run_git_cmd("rev-parse", "--show-toplevel")
    if rc != 0 or not root:
        err = f"Error determining repository root: {stderr}"
        audit_log("enter_worktree", {"name": name, "path": path}, "error", err)
        return err

    original_cwd = os.getcwd()

    # 3. Enter existing worktree by path
    if path:
        target_path = Path(path).resolve()
        rc, wt_list, _ = _run_git_cmd("worktree", "list", "--porcelain", cwd=root)
        if str(target_path) not in wt_list:
            err = f"Error: Path '{target_path}' is not a registered worktree in this repository."
            audit_log("enter_worktree", {"path": str(target_path)}, "error", err)
            return err

        try:
            os.chdir(target_path)
            _active_worktree_session = {
                "path": str(target_path),
                "branch": None,
                "original_cwd": original_cwd,
                "created_by_yolo": False,
            }
            audit_log("enter_worktree", {"path": str(target_path)}, "success")
            return f"Entered existing worktree at '{target_path}'. Working directory updated."
        except Exception as exc:
            err = f"Failed to switch directory to '{target_path}': {exc}"
            audit_log("enter_worktree", {"path": str(target_path)}, "error", err)
            return err

    # 4. Create new isolated worktree
    token = secrets.token_hex(4)
    clean_name = (name or f"task-{token}").replace(" ", "-").replace("/", "-")
    branch_name = f"yolo/worktree/{clean_name}"
    worktree_dir = Path(root) / ".yolo" / "worktrees" / clean_name
    worktree_dir.parent.mkdir(parents=True, exist_ok=True)

    # Ensure branch or worktree directory doesn't collide
    if worktree_dir.exists():
        worktree_dir = Path(root) / ".yolo" / "worktrees" / f"{clean_name}-{token}"

    rc, _, stderr = _run_git_cmd(
        "worktree", "add", "-b", branch_name, str(worktree_dir), "HEAD", cwd=root
    )
    if rc != 0:
        err = f"Error creating git worktree: {stderr}"
        audit_log("enter_worktree", {"name": clean_name, "branch": branch_name}, "error", err)
        return err

    try:
        os.chdir(worktree_dir)
        _active_worktree_session = {
            "path": str(worktree_dir),
            "branch": branch_name,
            "original_cwd": original_cwd,
            "created_by_yolo": True,
        }
        audit_log("enter_worktree", {"path": str(worktree_dir), "branch": branch_name}, "success")
        return (
            f"Successfully created and entered isolated worktree:\n"
            f"  • Path: {worktree_dir}\n"
            f"  • Branch: {branch_name}\n"
            f"  • Original CWD: {original_cwd}\n"
            f"Session working directory has been switched. Use `exit_worktree` when finished."
        )
    except Exception as exc:
        err = f"Failed to switch working directory to '{worktree_dir}': {exc}"
        audit_log("enter_worktree", {"path": str(worktree_dir)}, "error", err)
        return err


@register_tool()
def exit_worktree(action: str = "keep", discard_changes: bool = False) -> str:
    """Exit an active worktree session and restore the original working directory.
    
    Parameters:
      - action: 'keep' (default) preserves the worktree on disk and its branch.
                'remove' cleans up the worktree directory and deletes the branch.
      - discard_changes: If action is 'remove', allows discarding uncommitted changes.
    """
    global _active_worktree_session

    if _active_worktree_session is None:
        return "No active worktree session in progress. Working directory unchanged."

    session_info = _active_worktree_session
    worktree_path = session_info["path"]
    original_cwd = session_info["original_cwd"]
    branch_name = session_info.get("branch")
    created_by_yolo = session_info.get("created_by_yolo", False)

    action_clean = action.strip().lower()
    if action_clean not in {"keep", "remove"}:
        return f"Error: Invalid action '{action}'. Must be 'keep' or 'remove'."

    if action_clean == "remove":
        # Check for uncommitted modifications
        rc, status, _ = _run_git_cmd("status", "--porcelain", cwd=worktree_path)
        if status and not discard_changes:
            err = (
                f"Worktree at '{worktree_path}' has uncommitted changes:\n{status}\n\n"
                f"Refusing to delete. Re-invoke with `discard_changes=True` to force deletion, "
                f"or use `action='keep'` to preserve."
            )
            audit_log("exit_worktree", {"action": "remove", "blocked": True}, "warning", err)
            return err

        # Move back to original CWD first before removing worktree
        try:
            os.chdir(original_cwd)
        except Exception:
            pass

        # Remove git worktree
        rc, _, stderr = _run_git_cmd(
            "worktree", "remove", "--force", worktree_path, cwd=original_cwd
        )
        if rc != 0:
            err = f"Warning: Failed to cleanly remove git worktree: {stderr}"
        else:
            err = None

        # Clean up branch if it was created by Yolo
        if created_by_yolo and branch_name:
            _run_git_cmd("branch", "-D", branch_name, cwd=original_cwd)

        _active_worktree_session = None
        audit_log("exit_worktree", {"action": "remove", "path": worktree_path}, "success")
        msg = f"Exited and removed worktree '{worktree_path}'. Restored CWD to '{original_cwd}'."
        if err:
            msg += f"\n{err}"
        return msg

    # action == 'keep'
    try:
        os.chdir(original_cwd)
    except Exception as exc:
        return f"Error restoring working directory to '{original_cwd}': {exc}"

    _active_worktree_session = None
    audit_log("exit_worktree", {"action": "keep", "path": worktree_path}, "success")
    return (
        f"Exited worktree '{worktree_path}'. Directory and branch '{branch_name or 'custom'}' "
        f"retained on disk. Working directory restored to '{original_cwd}'."
    )


@register_tool()
def list_worktrees() -> str:
    """List all git worktrees associated with the current repository."""
    rc, stdout, stderr = _run_git_cmd("worktree", "list")
    if rc != 0:
        return f"Error listing worktrees: {stderr}"
    lines = stdout.splitlines()
    formatted = []
    current_path = os.getcwd()
    for line in lines:
        parts = line.split()
        if parts:
            wt_path = parts[0]
            marker = " (CURRENT)" if os.path.realpath(wt_path) == os.path.realpath(current_path) else ""
            formatted.append(f"  • {line}{marker}")
    audit_log("list_worktrees", {"count": len(lines)}, "success")
    return "Repository Worktrees:\n" + ("\n".join(formatted) if formatted else "  (none)")

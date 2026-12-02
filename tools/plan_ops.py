import datetime
from pathlib import Path

from tools.base import YOLO_HOME, audit_log
from tools.registry import register_tool

_plan_mode_active: bool = False
PLANS_DIR = YOLO_HOME / "plans"

PLAN_MODE_BLOCKED_TOOLS = frozenset(
    {
        "write_file",
        "edit_file",
        "edit_file_notebook",
        "delete_file",
        "move_file",
        "copy_file",
        "make_dir",
        "run_bash",
        "powershell",
        "repl",
        "terminal_start",
        "terminal_send",
        "terminal_stop",
        "terminal_interactive_run",
        "terminal_env",
        "process_manage",
        "long_running_job",
        "create_artifact",
        "refactor_code",
        "git_commit",
        "git_branch",
        "git_stash",
        "enter_worktree",
        "exit_worktree",
        "gui_action",
        "gui_mouse_move",
        "gui_mouse_click",
        "gui_type_text",
        "gui_press_key",
        "gui_click_element",
        "gui_scroll_screen",
        "browser_click",
        "browser_click_at",
        "browser_type",
        "browser_press_key",
        "browser_batch",
        "memory_wipe",
        "memory_delete",
        "update_user_identity",
        "develop_new_skill",
        "optimize_skill",
        "schedule_task",
        "schedule_daily_task",
        "cancel_scheduled_task",
    }
)


def is_plan_mode_active() -> bool:
    """Return whether the current agent session is in read-only plan mode."""
    return _plan_mode_active


def is_tool_blocked_in_plan_mode(tool_name: str) -> bool:
    """Return True if the tool is disallowed while read-only Plan Mode is active."""
    if not _plan_mode_active:
        return False
    return tool_name in PLAN_MODE_BLOCKED_TOOLS


@register_tool()
def enter_plan_mode() -> str:
    """Enter read-only Plan Mode to design and reason about complex changes safely before executing.
    
    In plan mode:
      - Use read-only tools (search, grep, file_info, read_file) to thoroughly explore code.
      - Do not edit files, delete files, or run destructive bash commands.
      - Once you have formulated your approach, call `exit_plan_mode(plan=...)` to submit the plan.
    """
    global _plan_mode_active
    _plan_mode_active = True
    audit_log("enter_plan_mode", {}, "success")
    return (
        "Entered Plan Mode.\n"
        "You are now in read-only planning mode. Focus on gathering context, identifying edge cases, "
        "and formulating a step-by-step implementation strategy. When finished, call `exit_plan_mode(plan=...)`."
    )


@register_tool()
def exit_plan_mode(plan: str) -> str:
    """Exit Plan Mode and submit your comprehensive implementation plan for user review.
    
    Parameters:
      - plan: Detailed markdown text describing the proposed changes, affected files,
              steps, and verification strategy.
    """
    global _plan_mode_active
    clean_plan = plan.strip()
    if not clean_plan:
        err = "Error: `plan` must not be empty. Provide a complete implementation strategy."
        audit_log("exit_plan_mode", {"valid": False}, "error", err)
        return err

    _plan_mode_active = False
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    PLANS_DIR.mkdir(parents=True, exist_ok=True)
    plan_file = PLANS_DIR / f"plan_{ts}.md"

    try:
        with open(plan_file, "w", encoding="utf-8") as f:
            f.write(clean_plan)
        saved_note = f"Plan saved to {plan_file}."
    except Exception as exc:
        saved_note = f"Note: Could not persist plan to disk ({exc})."

    audit_log("exit_plan_mode", {"plan_length": len(clean_plan), "file": str(plan_file)}, "success")
    return (
        f"Plan Mode completed.\n{saved_note}\n\n"
        f"--- IMPLEMENTATION PLAN ---\n{clean_plan}\n---------------------------\n\n"
        f"Ready to proceed with execution."
    )

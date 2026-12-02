import json
import os
import tempfile
from pathlib import Path
import pytest
from unittest.mock import patch, MagicMock

from tools.todo_ops import todo_write, todo_read, get_todos, TODO_FILE_PATH
from tools.interaction_ops import (
    ask_user_question,
    get_pending_questions,
    clear_pending_questions,
    set_question_handler,
)
from tools.plan_ops import (
    enter_plan_mode,
    exit_plan_mode,
    is_plan_mode_active,
    is_tool_blocked_in_plan_mode,
)
from tools.worktree_ops import enter_worktree, exit_worktree, list_worktrees
from tools.mcp_manager import refresh_mcp_tools, wait_for_mcp_servers, mcp_manager
from tools.background_ops import list_background_tasks
from tools.notebook_ops import edit_file_notebook
from tools.lsp_ops import lsp
from tools.browser_ops import browser_batch
from tools.repl_ops import repl
from tools.tool_search_ops import tool_search
from tools.notification_ops import push_notification
from tools.snooze_ops import snooze
from tools.trigger_ops import remote_trigger
from tools.teach_ops import request_teach_access, teach_step, _load_teach_session
from tools.system_ops import powershell
from tools.registry import TOOL_REGISTRY
import tools
from tool_dispatcher import execute_tool_direct


def test_todo_write_and_read(tmp_path, monkeypatch):
    test_todo_file = tmp_path / "todos.json"
    monkeypatch.setattr("tools.todo_ops.TODO_FILE_PATH", test_todo_file)

    # 1. Invalid input
    assert "must be a list" in todo_write("not a list")
    assert "empty 'content'" in todo_write([{"id": 1, "content": ""}])
    assert "invalid status" in todo_write([{"id": 1, "content": "Task 1", "status": "unknown"}])

    # 2. Reject multiple in_progress tasks
    multi_in_prog = [
        {"id": 1, "content": "Step 1", "status": "in_progress"},
        {"id": 2, "content": "Step 2", "status": "in_progress"},
    ]
    assert "At most one task may be 'in_progress'" in todo_write(multi_in_prog)

    # 3. Valid write
    valid_todos = [
        {"id": 1, "content": "Set up environment", "status": "completed"},
        {"id": 2, "content": "Implement core logic", "status": "in_progress"},
        {"id": 3, "content": "Run tests", "status": "pending"},
    ]
    res = todo_write(valid_todos)
    assert "[✓] 1. Set up environment" in res
    assert "[▶] 2. Implement core logic (in progress)" in res
    assert "[ ] 3. Run tests" in res

    # 4. Read back
    read_res = todo_read()
    assert "Task List (1/3 completed):" in read_res
    assert "[✓] 1. Set up environment" in read_res


def test_ask_user_question(tmp_path, monkeypatch):
    test_questions_file = tmp_path / "pending_questions.json"
    monkeypatch.setattr("tools.interaction_ops.PENDING_QUESTIONS_PATH", test_questions_file)

    # Invalid cases
    assert "must be a non-empty list" in ask_user_question([])
    assert "at least 2 selectable options" in ask_user_question([{"question": "Q1", "options": ["Only one"]}])

    # Valid question
    questions = [
        {
            "question": "Which architecture pattern should we use?",
            "options": ["Decoupled Agent Core (Recommended)", "Monolithic Script"],
            "multi_select": False,
        }
    ]
    res = ask_user_question(questions)
    assert "Which architecture pattern should we use?" in res
    assert "[1] Decoupled Agent Core (Recommended)" in res
    assert "[2] Monolithic Script" in res
    assert "[Other] Provide custom response" in res
    assert test_questions_file.exists()


def test_plan_mode(tmp_path, monkeypatch):
    test_plans_dir = tmp_path / "plans"
    monkeypatch.setattr("tools.plan_ops.PLANS_DIR", test_plans_dir)

    assert not is_plan_mode_active()

    # Enter plan mode
    enter_res = enter_plan_mode()
    assert "Entered Plan Mode" in enter_res
    assert is_plan_mode_active()

    # Exit plan mode with empty plan (rejected)
    assert "must not be empty" in exit_plan_mode("")
    assert is_plan_mode_active()

    # Exit plan mode with valid plan
    plan_text = "## Step 1: Add new tools\n## Step 2: Write tests"
    exit_res = exit_plan_mode(plan_text)
    assert "Plan Mode completed" in exit_res
    assert "IMPLEMENTATION PLAN" in exit_res
    assert not is_plan_mode_active()
    assert len(list(test_plans_dir.glob("plan_*.md"))) == 1


def test_worktree_ops(tmp_path, monkeypatch):
    monkeypatch.setattr("os.chdir", MagicMock())
    # Mock git operations
    with patch("tools.worktree_ops._run_git_cmd") as mock_git:
        # Mock not inside git repo
        mock_git.return_value = (1, "", "fatal: not a git repo")
        assert "not inside a git repository" in enter_worktree(name="test")

        # Mock success creating worktree
        mock_git.side_effect = [
            (0, "true", ""),          # rev-parse --is-inside-work-tree
            (0, str(tmp_path), ""),   # rev-parse --show-toplevel
            (0, "", ""),              # worktree add
        ]
        enter_res = enter_worktree(name="feat-claude")
        assert "Successfully created and entered isolated worktree" in enter_res
        assert "feat-claude" in enter_res

        # Attempt to enter another worktree while already in one
        assert "Already inside an active worktree session" in enter_worktree(name="second")

        # Exit worktree keep
        exit_res = exit_worktree(action="keep")
        assert "Exited worktree" in exit_res
        assert "retained on disk" in exit_res

        # Exit when none active
        assert "No active worktree session in progress" in exit_worktree()


@pytest.mark.asyncio
async def test_mcp_tools():
    # Test wait_for_mcp_servers
    with patch.object(mcp_manager, "initialize", return_value=None):
        res = await wait_for_mcp_servers(servers=["test_server"], timeout=0.1)
        assert "MCP Server Connection Status" in res

    # Test refresh_mcp_tools
    with patch.object(mcp_manager, "refresh_tools", return_value={"servers": {"srv1": "connected (2 tools)"}, "added": ["srv1__toolA"], "removed": []}):
        res = await refresh_mcp_tools(server="srv1")
        assert "Added tools: srv1__toolA" in res


def test_schema_alignment_has_zero_drift():
    import inspect

    special = {
        "compact_conversation",
        "working_memory_set",
        "working_memory_get",
        "working_memory_clear",
        "consolidate_memories",
        "memory_stats",
        "codebase_index",
        "codebase_search",
    }
    injected = {"user_id", "session", "router", "confirm_func", "background_Start_callback"}
    for schema_entry in tools.TOOLS_SCHEMAS:
        fn_spec = schema_entry["function"]
        name = fn_spec["name"]
        if name in special or name in tools.PLUGIN_HANDLERS:
            continue
        assert name in TOOL_REGISTRY, f"Tool '{name}' in TOOLS_SCHEMAS is missing from TOOL_REGISTRY"
        func = TOOL_REGISTRY[name]
        sig = inspect.signature(func)
        has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
        if not has_var_kw:
            schema_props = set(fn_spec.get("parameters", {}).get("properties", {}).keys())
            func_params = set(sig.parameters.keys()) - injected
            assert schema_props <= func_params, (
                f"Tool '{name}' schema properties {schema_props - func_params} not accepted by function {func_params}"
            )


@pytest.mark.asyncio
async def test_gap_fixes_compact_and_plan_enforcement(tmp_path, monkeypatch):
    # 1. compact_conversation returns a descriptive non-empty string via execute_tool_direct
    dummy_session = MagicMock()
    dummy_session.message_history = [{"role": "user", "content": "Hello"}]
    compact_res = await execute_tool_direct(
        "compact_conversation",
        {},
        user_id=1,
        signal_handler=None,
        session=dummy_session,
    )
    assert isinstance(compact_res, str) and compact_res.strip()
    assert "Error: Tool returned no result" not in compact_res
    assert "already compact" in compact_res

    # 2. Plan mode enforcement in execute_tool_direct
    monkeypatch.setattr("tools.plan_ops.PLANS_DIR", tmp_path / "plans")
    enter_plan_mode()
    try:
        assert is_tool_blocked_in_plan_mode("write_file")
        assert is_tool_blocked_in_plan_mode("run_bash")
        assert is_tool_blocked_in_plan_mode("edit_file_notebook")
        assert not is_tool_blocked_in_plan_mode("read_file")
        assert not is_tool_blocked_in_plan_mode("lsp")
        assert not is_tool_blocked_in_plan_mode("exit_plan_mode")

        blocked_res = await execute_tool_direct(
            "write_file",
            {"path": str(tmp_path / "blocked.txt"), "content": "nope"},
            user_id=1,
            signal_handler=None,
        )
        assert "blocked while Plan Mode is active" in blocked_res
        assert not (tmp_path / "blocked.txt").exists()
    finally:
        exit_plan_mode("## Approved Plan\n1. Proceed safely.")

    assert not is_plan_mode_active()


def test_gap_fixes_questions_todos_and_background_tasks(tmp_path, monkeypatch):
    test_todo_file = tmp_path / "todos.json"
    test_questions_file = tmp_path / "pending_questions.json"
    monkeypatch.setattr("tools.todo_ops.TODO_FILE_PATH", test_todo_file)
    monkeypatch.setattr("tools.interaction_ops.PENDING_QUESTIONS_PATH", test_questions_file)

    todo_write([{"id": 1, "content": "Verify TUI and API helpers", "status": "in_progress"}])
    todos = get_todos()
    assert len(todos) == 1 and todos[0]["content"] == "Verify TUI and API helpers"

    # Without callback handler, questions remain pending
    ask_user_question([{"question": "Pick one?", "options": ["Option 1", "Option 2"]}])
    pending = get_pending_questions()
    assert len(pending) == 1
    clear_pending_questions()
    assert get_pending_questions() == []

    # With callback handler, question is answered synchronously
    set_question_handler(lambda qs: "Option 1 selected by callback")
    try:
        ans = ask_user_question([{"question": "Pick one?", "options": ["Option 1", "Option 2"]}])
        assert "Option 1 selected by callback" in ans
    finally:
        set_question_handler(None)

    bg_out = list_background_tasks(user_id=1, limit=5)
    assert isinstance(bg_out, str) and bg_out.strip()


def test_edit_file_notebook(tmp_path):
    nb_path = tmp_path / "sample.ipynb"
    nb_content = {
        "cells": [
            {
                "cell_type": "markdown",
                "metadata": {},
                "source": ["# Title\n"],
            },
            {
                "cell_type": "code",
                "metadata": {},
                "execution_count": 1,
                "outputs": [{"output_type": "stream", "text": ["old\n"]}],
                "source": ["print('old')\n"],
            },
        ],
        "metadata": {},
        "nbformat": 4,
        "nbformat_minor": 5,
    }
    nb_path.write_text(json.dumps(nb_content), encoding="utf-8")

    # Replace cell 1
    res_replace = edit_file_notebook(
        str(nb_path),
        cell_number=1,
        new_source="print('updated')\nx = 10",
        edit_mode="replace",
        confirm_func=lambda *args: True,
    )
    assert "Replaced" in res_replace and "cell 1" in res_replace
    data = json.loads(nb_path.read_text(encoding="utf-8"))
    assert "".join(data["cells"][1]["source"]) == "print('updated')\nx = 10"
    assert data["cells"][1]["outputs"] == []

    # Insert at cell 1
    res_insert = edit_file_notebook(
        str(nb_path),
        cell_number=1,
        new_source="## Subtitle",
        cell_type="markdown",
        edit_mode="insert",
        confirm_func=lambda *args: True,
    )
    assert "Inserted" in res_insert and "index 1" in res_insert
    data = json.loads(nb_path.read_text(encoding="utf-8"))
    assert len(data["cells"]) == 3
    assert data["cells"][1]["cell_type"] == "markdown"

    # Delete cell 0
    res_delete = edit_file_notebook(
        str(nb_path),
        cell_number=0,
        edit_mode="delete",
        confirm_func=lambda *args: True,
    )
    assert "Deleted" in res_delete and "index 0" in res_delete
    data = json.loads(nb_path.read_text(encoding="utf-8"))
    assert len(data["cells"]) == 2


def test_lsp_operations(tmp_path):
    src_file = tmp_path / "sample_mod.py"
    src_file.write_text(
        'def helper_func(val: int) -> int:\n'
        '    """Add one to val."""\n'
        '    return val + 1\n\n'
        'class WorkerEngine:\n'
        '    """Executes helper_func."""\n'
        '    def run(self, x: int) -> int:\n'
        '        return helper_func(x)\n',
        encoding="utf-8",
    )

    doc_syms = lsp("documentSymbol", str(src_file), confirm_func=lambda *args: True)
    assert "helper_func" in doc_syms
    assert "WorkerEngine" in doc_syms

    ws_syms = lsp("workspaceSymbol", str(src_file), query="helper_func", confirm_func=lambda *args: True)
    assert "helper_func" in ws_syms

    goto_def = lsp("goToDefinition", str(src_file), line=8, character=16, confirm_func=lambda *args: True)
    assert "helper_func" in goto_def and ":1:" in goto_def

    hover_res = lsp("hover", str(src_file), line=1, character=6, confirm_func=lambda *args: True)
    assert "Add one to val." in hover_res

    refs_res = lsp("findReferences", str(src_file), line=1, character=6, confirm_func=lambda *args: True)
    assert "helper_func" in refs_res

    impl_res = lsp("goToImplementation", str(src_file), line=5, character=8, confirm_func=lambda *args: True)
    assert "WorkerEngine" in impl_res

    prep_res = lsp("prepareCallHierarchy", str(src_file), line=7, character=9, confirm_func=lambda *args: True)
    assert "run" in prep_res

    in_calls = lsp("incomingCalls", str(src_file), line=1, character=6, confirm_func=lambda *args: True)
    assert "run" in in_calls

    out_calls = lsp("outgoingCalls", str(src_file), line=7, character=9, confirm_func=lambda *args: True)
    assert "helper_func" in out_calls


@pytest.mark.asyncio
async def test_browser_batch(monkeypatch):
    # Reject nested browser_batch
    nested_err = await browser_batch([{"name": "browser_batch", "input": {}}])
    assert "nested `browser_batch` is not allowed" in nested_err

    # Mock browser_navigate and browser_extract_text to verify sequential execution and stop-on-error
    calls = []

    async def fake_nav(url: str) -> str:
        calls.append(("nav", url))
        if "fail" in url:
            return "Error: navigation failed"
        return f"Navigated to {url}"

    async def fake_extract() -> str:
        calls.append(("extract", ""))
        return "Page body text"

    import tools.browser_ops as b_ops
    monkeypatch.setattr(b_ops, "browser_navigate", fake_nav)
    monkeypatch.setattr(b_ops, "browser_extract_text", fake_extract)

    ok_res = await browser_batch([
        {"name": "browser_navigate", "input": {"url": "https://example.com"}},
        {"name": "browser_extract_text"},
    ])
    assert "[Step 1: browser_navigate]" in ok_res
    assert "[Step 2: browser_extract_text]" in ok_res
    assert len(calls) == 2

    err_res = await browser_batch([
        {"name": "browser_navigate", "input": {"url": "https://fail.example.com"}},
        {"name": "browser_extract_text"},
    ])
    assert "Batch stopped at step 1 due to error." in err_res
    assert len(calls) == 3  # second step did not run


@pytest.mark.asyncio
async def test_repl():
    res1 = await repl("a = 21\nb = a * 2\nprint(b)", language="python", reset=True)
    assert "42" in res1

    # Persistent variable across calls + top-level expression evaluation
    res2 = await repl("b + 8", language="python")
    assert "50" in res2

    # Invalid language rejected cleanly
    res3 = await repl("echo nope", language="bash")
    assert "must be 'python' or 'javascript'" in res3


def test_tool_search():
    sel_res = tool_search("select:read_file,edit_file")
    assert "read_file" in sel_res and "edit_file" in sel_res

    kw_res = tool_search("+notebook cell_number", max_results=3)
    assert "edit_file_notebook" in kw_res


def test_push_notification_and_snooze(tmp_path, monkeypatch):
    notif_file = tmp_path / "notifications.json"
    snooze_file = tmp_path / "snoozes.json"
    monkeypatch.setattr("tools.notification_ops.NOTIFICATIONS_FILE", notif_file)
    monkeypatch.setattr("tools.snooze_ops.SNOOZE_FILE", snooze_file)

    with patch("subprocess.run") as mock_run:
        mock_run.return_value = MagicMock(returncode=0)
        notif_res = push_notification("Line 1\nLine 2", title="Ciel Alert", urgency="normal")
        assert "Line 1 Line 2" in notif_res
        records = json.loads(notif_file.read_text(encoding="utf-8"))
        assert len(records) == 1 and records[0]["message"] == "Line 1 Line 2"

    # Snooze clamps to [60, 3600]
    snooze_res = snooze(10, reason="Waiting for CI build", prompt="Check CI status")
    assert "60 seconds" in snooze_res
    assert "clamped from 10s" in snooze_res
    snooze_records = json.loads(snooze_file.read_text(encoding="utf-8"))
    assert len(snooze_records) == 1 and snooze_records[0]["delay_seconds"] == 60


def test_remote_trigger_and_teach_mode(tmp_path, monkeypatch):
    monkeypatch.setattr("tools.trigger_ops.TRIGGERS_FILE", tmp_path / "triggers.json")
    monkeypatch.setattr("tools.teach_ops.TEACH_SESSION_FILE", tmp_path / "teach.json")

    create_res = remote_trigger(
        "create",
        body={"name": "Nightly Audit", "prompt": "Run audit suite", "cron_expression": "0 2 * * *"},
    )
    created = json.loads(create_res)["trigger"]
    trig_id = created["trigger_id"]

    list_res = json.loads(remote_trigger("list"))
    assert len(list_res["triggers"]) == 1

    update_res = json.loads(remote_trigger("update", trigger_id=trig_id, body={"enabled": False}))
    assert update_res["trigger"]["enabled"] is False

    run_res = json.loads(remote_trigger("run", trigger_id=trig_id))
    assert run_res["status"] == "triggered"
    assert run_res["trigger_id"] == trig_id

    # Teach mode
    access_res = request_teach_access("VS Code", "Configure Python debugger launch.json")
    assert "Teach Mode activated" in access_res
    step_res = teach_step(
        "Click the Run and Debug icon in the Activity Bar.",
        anchor="Run and Debug",
        expected_action="Click the sidebar icon",
        step_number=1,
        total_steps=3,
    )
    assert "Step 1/3" in step_res
    session = _load_teach_session()
    assert session["active"] is True and len(session["steps"]) == 1


def test_powershell_tool(tmp_path, monkeypatch):
    assert "non-empty string" in powershell("")
    with patch("tools.system_ops._find_powershell_executable", return_value="/usr/bin/pwsh"):
        with patch("subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(
                returncode=0,
                stdout=f"Hello from PS\n__CIEL_PWSH_CWD__:{tmp_path}\n",
                stderr="",
            )
            out = powershell("Write-Output 'Hello from PS'", timeout=30, description="Test PS")
            assert "Hello from PS" in out
            assert "__CIEL_PWSH_CWD__" not in out

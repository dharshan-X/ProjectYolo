"""Test slash commands, subagents/workers, and worker manager in TUI."""

from unittest.mock import AsyncMock, Mock, patch

import pytest
from textual.widgets import Button, Input, OptionList, Static, TextArea

import tui
from session import Session
from tui_commands import matching_commands, parse_agent_request
from tui_widgets import AsciiLoader, ChatMessage, CommandMenu, UserInput, WelcomeCard
from tui_workers import WorkerLaunchConfirmation, WorkerManager


@pytest.fixture
def app_factory(monkeypatch):
    monkeypatch.setenv("YOLO_DISPLAY_NAME", "Dharshan")
    monkeypatch.setattr(tui.database_ops, "list_background_tasks", Mock(return_value=[]))
    monkeypatch.setattr(tui.monitoring, "build_health_payload", Mock(return_value={}))
    monkeypatch.setattr(tui.LogWidget, "update_logs", Mock())

    def create(history=None, yolo_mode=True):
        manager = Mock()
        manager.memory = None
        sess = Session(user_id=7, message_history=history or [])
        sess.yolo_mode = yolo_mode
        manager.get_or_create.return_value = sess
        app = tui.AgenticIDE(user_id=7, session_manager=manager)
        return app

    return create


def test_parse_agent_request():
    role, task = parse_agent_request("reviewer Check the latest changes")
    assert role == "reviewer"
    assert task == "Check the latest changes"

    role, task = parse_agent_request('"Frontend Engineer" Build the settings page with tabs')
    assert role == "Frontend Engineer"
    assert task == "Build the settings page with tabs"

    with pytest.raises(ValueError, match="Use /agent <role> <task>"):
        parse_agent_request("")

    with pytest.raises(ValueError, match="Provide a task after the role"):
        parse_agent_request("reviewer")

    with pytest.raises(ValueError, match="under 100 characters"):
        parse_agent_request(f"{'a' * 105} some task")


@pytest.mark.asyncio
async def test_command_menu_typing_navigation_completion(app_factory):
    app = app_factory()
    async with app.run_test(size=(86, 28)) as pilot:
        user_input = app.query_one(UserInput)
        menu = app.query_one(CommandMenu)

        assert not menu.display

        # Type '/'
        await pilot.press("/")
        await pilot.pause()
        assert menu.display
        assert len(menu.commands) == len(matching_commands("/"))
        assert menu.selected == 0

        # Navigate down
        await pilot.press("down")
        await pilot.pause()
        assert menu.selected == 1

        # Navigate up
        await pilot.press("up")
        await pilot.pause()
        assert menu.selected == 0

        # Tab completion
        await pilot.press("tab")
        await pilot.pause()
        assert not menu.display
        # Should have completed the first command into user_input
        assert user_input.value.startswith("/")

        # Press Escape to close menu when open
        user_input.value = "/"
        await pilot.pause()
        assert menu.display
        await pilot.press("escape")
        await pilot.pause()
        assert not menu.display


@pytest.mark.asyncio
async def test_slash_help_and_mode_commands(app_factory):
    app = app_factory()
    async with app.run_test(size=(86, 28)) as pilot:
        await pilot.press(*"/help", "enter")
        await pilot.pause()
        messages = list(app.query(ChatMessage))
        assert any("Ciel Code commands" in msg._content for msg in messages)

        # Toggle mode to safe
        await pilot.press(*"/mode safe", "enter")
        await pilot.pause()
        assert not app.session.yolo_mode
        messages = list(app.query(ChatMessage))
        assert any("Switched to **SAFE mode**" in msg._content for msg in messages)

        # Invalid mode
        await pilot.press(*"/mode invalid", "enter")
        await pilot.pause()
        messages = list(app.query(ChatMessage))
        assert any("Use `/mode safe`" in msg._content for msg in messages)


@pytest.mark.asyncio
async def test_agent_launch_yolo_mode(app_factory, monkeypatch):
    spawn_mock = AsyncMock(return_value="Spawned worker w_123")
    monkeypatch.setattr(tui.team_ops, "spawn_worker", spawn_mock)

    app = app_factory(yolo_mode=True)
    async with app.run_test(size=(86, 28)) as pilot:
        await pilot.press(*"/agent reviewer Check the test suite", "enter")
        await app.workers.wait_for_complete()
        await pilot.pause()

        spawn_mock.assert_awaited_once_with(
            user_id=7, role="reviewer", objective="Check the test suite",
            model=app.session.llm_model,
        )
        assert any("Spawned worker w_123" in msg._content for msg in app.query(ChatMessage))


@pytest.mark.asyncio
async def test_agent_launch_safe_mode_flow(app_factory, monkeypatch):
    spawn_mock = AsyncMock(return_value="Spawned worker w_456")
    monkeypatch.setattr(tui.team_ops, "spawn_worker", spawn_mock)

    app = app_factory()
    async with app.run_test(size=(86, 28)) as pilot:
        # Switch to safe mode
        await pilot.press(*"/mode safe", "enter")
        await pilot.pause()
        assert not app.session.yolo_mode

        await pilot.press(*"/agent qa Test login flow", "enter")
        await pilot.pause()

        # Confirmation modal should be visible
        assert isinstance(app.screen, WorkerLaunchConfirmation)
        assert app.screen.role == "qa"
        assert app.screen.objective == "Test login flow"

        # Click Cancel
        await pilot.click("#cancel-worker-launch")
        await app.workers.wait_for_complete()
        await pilot.pause()

        spawn_mock.assert_not_awaited()
        assert any("Worker launch cancelled" in msg._content for msg in app.query(ChatMessage))

        # Try again and approve
        await pilot.press(*"/agent qa Test login flow", "enter")
        await pilot.pause()
        assert isinstance(app.screen, WorkerLaunchConfirmation)

        await pilot.click("#confirm-worker-launch")
        await app.workers.wait_for_complete()
        await pilot.pause()

        spawn_mock.assert_awaited_once()
        assert any("Spawned worker w_456" in msg._content for msg in app.query(ChatMessage))


@pytest.mark.asyncio
async def test_workers_inspect_and_stop_commands(app_factory, monkeypatch):
    cancel_mock = Mock(return_value="Worker w_100 stopped.")
    cancel_all_mock = Mock(return_value="Cancelled 2 worker(s).")
    monkeypatch.setattr(tui.team_ops, "cancel_worker", cancel_mock)
    monkeypatch.setattr(tui.team_ops, "cancel_all_workers", cancel_all_mock)
    monkeypatch.setattr(
        tui.database_ops, "read_worker_task",
        Mock(side_effect=lambda uid, tid: {
            "task_id": tid, "objective": "Do review", "status": "completed",
            "result": "All tests pass", "history": []
        } if tid == "w_100" else None)
    )

    app = app_factory()
    async with app.run_test(size=(86, 28)) as pilot:
        # Inspect existing worker
        await pilot.press(*"/workers w_100", "enter")
        await pilot.pause()
        assert any("w_100 · completed" in msg._content for msg in app.query(ChatMessage))

        # Inspect non-existent worker
        await pilot.press(*"/workers w_999", "enter")
        await pilot.pause()
        assert any("Worker not found" in msg._content for msg in app.query(ChatMessage))

        # Stop specific worker
        await pilot.press(*"/workers stop w_100", "enter")
        await pilot.pause()
        cancel_mock.assert_called_once_with(7, "w_100")
        assert any("Worker w_100 stopped." in msg._content for msg in app.query(ChatMessage))

        # Stop all workers
        await pilot.press(*"/workers stop all", "enter")
        await pilot.pause()
        cancel_all_mock.assert_called_once_with(7)
        assert any("Cancelled 2 worker(s)." in msg._content for msg in app.query(ChatMessage))


@pytest.mark.asyncio
async def test_worker_manager_modal(app_factory, monkeypatch):
    fake_tasks = [
        {"task_id": "w_1", "objective": "Fix styling", "status": "running", "created_at": "2026-10-15 10:00"},
        {"task_id": "w_2", "objective": "Write docs", "status": "completed", "created_at": "2026-10-15 11:00"},
    ]
    monkeypatch.setattr(tui.database_ops, "list_worker_tasks", Mock(return_value=fake_tasks))
    monkeypatch.setattr(
        tui.database_ops, "read_worker_task",
        Mock(side_effect=lambda uid, tid: {
            "task_id": tid, "objective": "Objective " + tid, "status": "running" if tid == "w_1" else "completed",
            "result": "Result " + tid, "history": []
        })
    )
    cancel_mock = Mock(return_value="Worker w_1 stopped.")
    monkeypatch.setattr(tui.team_ops, "cancel_worker", cancel_mock)

    app = app_factory()
    async with app.run_test(size=(100, 35)) as pilot:
        # Open WorkerManager via action or Ctrl+G
        await pilot.press("ctrl+g")
        await pilot.pause()
        assert isinstance(app.screen, WorkerManager)

        manager = app.screen
        assert manager.query_one("#worker-title") is not None
        assert manager.selected_id == "w_1"

        # Stop selected worker
        await pilot.click("#stop-worker")
        await pilot.pause()
        cancel_mock.assert_called_once_with(7, "w_1")

        # Select option w_2
        options = manager.query_one("#worker-list", OptionList)
        options.highlighted = 1
        await pilot.pause()
        assert manager.selected_id == "w_2"

        # Close manager modal
        await pilot.click("#close-workers")
        await pilot.pause()
        assert not isinstance(app.screen, WorkerManager)


def test_tool_calling_and_result_tree_formatting():
    # Read tool call and result
    call = tui.format_tool_call_for_chat("read_file", {"path": "server/test.js"})
    assert "●" in call
    assert "Read(" in call
    assert "server/test.js" in call

    res = tui.format_tool_completed_for_chat(
        "read_file", {"path": "server/test.js"}, "line1\nline2\nline3", success=True
    )
    assert "●" in res
    assert "Read(" in res
    assert "└ Read 3 lines" in res

    # Bash error
    bash_res = tui.format_tool_completed_for_chat(
        "run_bash", {"command": "npm test"}, "Error: Command failed\n(exit code 1)", success=False
    )
    assert "●" in bash_res
    assert "Bash(" in bash_res
    assert "└ Error: Command failed" in bash_res
    assert "└── (exit code 1)" in bash_res


def test_mew_mascot_rendering():
    card = WelcomeCard()
    mascot = card._mascot()
    assert len(mascot) == 3
    # Check Mew pink color
    assert mascot[0].style == "#e8a4b8"


def test_ascii_loader_and_gist():
    loader = AsciiLoader(message="Reading foo.py...")
    assert "Reading foo.py..." in loader.message
    loader._advance()
    assert loader.frame_idx == 1

    # tool_gist helper
    assert tui.tool_gist("read_file", {"path": "src/app.py"}) == "Reading src/app.py..."
    assert tui.tool_gist("edit_file", {"path": "src/app.py"}) == "Editing src/app.py..."
    assert tui.tool_gist("run_bash", {"command": "git status"}) == "Running git status..."
    assert tui.tool_gist("spawn_worker", {"role": "qa"}) == "Starting worker: qa..."



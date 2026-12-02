"""Exercise the real TUI layout and user flows without an LLM or live database."""

from unittest.mock import AsyncMock, Mock

import pytest
from rich.cells import cell_len
from textual.widgets import Input

import tui
from session import Session
from tui_widgets import ChatMessage, UserInput, WelcomeCard, TimerWidget


@pytest.fixture
def app_factory(monkeypatch):
    monkeypatch.setenv("YOLO_DISPLAY_NAME", "Dharshan")
    monkeypatch.setattr(tui.database_ops, "list_background_tasks", Mock(return_value=[]))
    monkeypatch.setattr(tui.monitoring, "build_health_payload", Mock(return_value={}))
    monkeypatch.setattr(tui.LogWidget, "update_logs", Mock())

    def create(history=None):
        manager = Mock()
        manager.memory = None
        manager.get_or_create.return_value = Session(user_id=7, message_history=history or [])
        return tui.AgenticIDE(user_id=7, session_manager=manager)

    return create


@pytest.mark.asyncio
async def test_welcome_layout_matches_reference_proportions(app_factory):
    app = app_factory()
    async with app.run_test(size=(86, 28)) as pilot:
        await pilot.pause()
        card = app.query_one(WelcomeCard)
        user_input = app.query_one(UserInput)
        assert card.region.x == 2 and card.region.y == 1
        assert card.region.width == 66 and card.region.height == 14
        assert user_input.region.y == 19
        assert user_input.has_focus
        assert not app.query_one("#work-panel").display
        assert not app.query_one("#chat-widget").display
        lines = card.render().plain.splitlines()
        assert all(cell_len(line) == card.size.width for line in lines)
        assert "Welcome back Dharshan!" in card.render().plain
        assert "No recent activity yet" in card.render().plain
        assert "YOLO mode" in card.render().plain
        tui.database_ops.list_background_tasks.assert_called_with(user_id=7)


@pytest.mark.asyncio
async def test_resize_keeps_input_visible_and_card_inside_terminal(app_factory):
    app = app_factory()
    async with app.run_test(size=(86, 28)) as pilot:
        for width, height in ((46, 28), (46, 24), (80, 24), (120, 40)):
            await pilot.resize_terminal(width, height)
            await pilot.pause()
            card = app.query_one(WelcomeCard)
            user_input = app.query_one(UserInput)
            assert card.region.right <= width
            assert user_input.region.bottom <= height
            assert user_input.region.width > 10
            assert all(cell_len(line) == card.size.width for line in card.render().plain.splitlines())


@pytest.mark.asyncio
async def test_typing_streaming_and_final_response(app_factory, monkeypatch):
    async def respond(prompt, session, signal_handler, memory_service):
        await signal_handler(tui.agent.TUIMessage.STREAM + ":Hello")
        await signal_handler(tui.agent.TUIMessage.STREAM + ":Hello from Yolo.")
        await signal_handler("__STREAM_END__:")
        return "Hello from Yolo."

    run = AsyncMock(side_effect=respond)
    monkeypatch.setattr(tui.agent, "run_agent_turn", run)
    app = app_factory()
    async with app.run_test(size=(86, 28)) as pilot:
        await pilot.press(*"test query")
        assert app.query_one(UserInput).value == "test query"
        assert not app.screen.has_class("show-work")
        await pilot.press("enter")
        await pilot.pause()
        await app.workers.wait_for_complete()
        messages = list(app.query(ChatMessage))
        assert [message.role for message in messages] == ["user", "assistant"]
        assert not app.query_one(WelcomeCard).display
        assert app.query_one(UserInput).has_focus
        assert not app.query_one(UserInput).disabled
        assert not app.busy
        run.assert_awaited_once()
        app.session_manager.save.assert_called_with(7)


@pytest.mark.asyncio
async def test_commands_resume_clear_and_toggle_dashboard(app_factory):
    history = [
        {"role": "system", "content": "Private system instructions"},
        {"role": "user", "content": "Previous request"},
        {"role": "assistant", "content": "Previous answer"},
    ]
    app = app_factory(history)
    async with app.run_test(size=(86, 28)) as pilot:
        await pilot.press(*"/resume", "enter")
        await pilot.pause()
        assert [message._content for message in app.query(ChatMessage)] == ["Previous request", "Previous answer"]
        await pilot.press(*"/clear", "enter")
        await pilot.pause()
        assert app.query_one(WelcomeCard).display
        assert not list(app.query(ChatMessage))
        assert app.session.message_history == history
        await pilot.press("ctrl+b")
        await pilot.pause()
        assert app.query_one("#work-panel").display
        await pilot.press("ctrl+b")
        await pilot.press(*"/mode safe", "enter")
        await pilot.pause()
        assert not app.session.yolo_mode
        app.session_manager.save.assert_called_with(7)


@pytest.mark.asyncio
async def test_timer_submission_does_not_start_an_agent(app_factory, monkeypatch):
    run = AsyncMock()
    monkeypatch.setattr(tui.agent, "run_agent_turn", run)
    app = app_factory()
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.press("ctrl+b")
        await pilot.pause()
        timer_input = app.query_one("#timer-input", Input)
        timer_input.focus()
        await pilot.press(*"1:30", "enter")
        await pilot.pause()
        assert app.query_one(TimerWidget).duration == 90
        assert not app.busy
        run.assert_not_awaited()


@pytest.mark.asyncio
async def test_nonstreamed_error_is_visible_and_input_recovers(app_factory, monkeypatch):
    run = AsyncMock(side_effect=RuntimeError("Provider is unavailable"))
    monkeypatch.setattr(tui.agent, "run_agent_turn", run)
    app = app_factory()
    async with app.run_test() as pilot:
        await pilot.press(*"hello", "enter")
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert any("Provider is unavailable" in message._content for message in app.query(ChatMessage))
        assert app.query_one(UserInput).has_focus
        assert not app.busy


@pytest.mark.asyncio
async def test_approval_waits_for_choice_without_duplicate_resume(app_factory, monkeypatch):
    async def pending(prompt, session, **kwargs):
        session.pending_confirmations = [{
            "action": "write_file", "path": "example.txt", "args": {}, "tool_call_id": "call-1"
        }]
        raise tui.agent.PendingConfirmationError("write_file", "example.txt", "call-1", {})

    run = AsyncMock(side_effect=pending)
    resolve = AsyncMock(return_value="Saved example.txt.")
    monkeypatch.setattr(tui.agent, "run_agent_turn", run)
    monkeypatch.setattr(tui.agent, "resolve_confirmations", resolve)
    app = app_factory()
    async with app.run_test(size=(100, 32)) as pilot:
        await pilot.press(*"save a file", "enter")
        await pilot.pause()
        assert isinstance(app.screen, tui.ConfirmationModal)
        resolve.assert_not_awaited()
        await pilot.click("#approve")
        await app.workers.wait_for_complete()
        await pilot.pause()
        run.assert_awaited_once()
        resolve.assert_awaited_once()
        assert any(message._content == "Saved example.txt." for message in app.query(ChatMessage))
        assert app.query_one(UserInput).has_focus


@pytest.mark.asyncio
async def test_mouse_down_on_detached_markdown_table_cell_does_not_crash(app_factory):
    from textual import events
    from textual.widgets import Markdown
    from textual.widgets._markdown import MarkdownTableCellContents
    from tui_widgets import ChatWidget

    table_md = "| Col A | Col B |\n| --- | --- |\n| val 1 | val 2 |"
    app = app_factory()
    async with app.run_test(size=(100, 32)) as pilot:
        app.show_conversation()
        chat = app.query_one(ChatWidget)
        await chat.update_live_message(table_md)
        await pilot.pause()

        cells = list(app.query(MarkdownTableCellContents))
        assert cells
        target_cell = cells[-1]
        region = app.screen.find_widget(target_cell).region

        # Reproduce the window during Markdown.update where a table cell has been
        # removed inside batch_update() before the next compositor reflow.
        mouse_down = events.MouseDown(
            None,
            x=region.x + 1,
            y=region.y,
            delta_x=0,
            delta_y=0,
            button=1,
            shift=False,
            meta=False,
            ctrl=False,
            screen_x=region.x + 1,
            screen_y=region.y,
        )
        with app.batch_update():
            await target_cell.remove()
            assert target_cell.parent is None
            await app.on_event(mouse_down)
        assert target_cell not in app.screen._compositor._full_map

        md = app.query_one(Markdown)
        assert md is not None
        chat.end_live_message()
        await pilot.pause()


@pytest.mark.asyncio
async def test_chat_message_deduplicates_identical_markdown_updates(app_factory, monkeypatch):
    from textual.widgets import Markdown
    from tui_widgets import ChatWidget

    app = app_factory()
    async with app.run_test(size=(100, 32)) as pilot:
        app.show_conversation()
        chat = app.query_one(ChatWidget)
        msg = chat.append_message("assistant", "| A | B |\n| - | - |\n| 1 | 2 |", streaming=True)
        await pilot.pause()

        md = msg.query_one(Markdown)
        update_calls = []
        orig_update = md.update

        def tracked_update(text):
            update_calls.append(text)
            return orig_update(text)

        monkeypatch.setattr(md, "update", tracked_update)

        # Identical streaming content should be a no-op
        await msg.update_text("| A | B |\n| - | - |\n| 1 | 2 |", streaming=True)
        assert update_calls == []

        # Ending streaming changes the text once (removes the cursor suffix)
        await msg.update_text("| A | B |\n| - | - |\n| 1 | 2 |", streaming=False)
        await msg.update_text("| A | B |\n| - | - |\n| 1 | 2 |", streaming=False)
        assert len(update_calls) == 1


@pytest.mark.asyncio
async def test_close_llm_stream_ignores_already_running_asyncgen():
    import agent

    class RunningStream:
        def __init__(self):
            self.closed = False

        async def aclose(self):
            self.closed = True
            raise RuntimeError("aclose(): asynchronous generator is already running")

    stream = RunningStream()
    await agent._close_llm_stream(stream)
    assert stream.closed is True

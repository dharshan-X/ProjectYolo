from textual.app import App, ComposeResult
from textual.containers import Horizontal, Vertical, Grid
from textual.widgets import Static, Button, Label
from textual.screen import ModalScreen
from textual.binding import Binding
from textual import events
from textual.theme import Theme
from tui_widgets import ChatWidget, UserInput, WorkWidget, LogWidget, StopwatchWidget, TimerWidget, WelcomeCard, CommandMenu
from tui_commands import command_help, matching_commands, parse_agent_request
from tui_workers import WorkerManager, WorkerLaunchConfirmation, worker_details
import asyncio
import agent
from session import SessionManager
import json
import monitoring
import getpass
import os
from datetime import datetime, timezone
from pathlib import Path
from tools import database_ops, team_ops
from tools.base import YOLO_LOG_FILE


def activity_age(timestamp: str) -> str:
    """Format SQLite's UTC timestamps for the compact welcome activity list."""
    try:
        created = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
        if created.tzinfo is None:
            created = created.replace(tzinfo=timezone.utc)
        seconds = max(0, int((datetime.now(timezone.utc) - created).total_seconds()))
    except (TypeError, ValueError):
        return "earlier"
    if seconds < 60:
        return "just now"
    if seconds < 3600:
        return f"{seconds // 60}m ago"
    if seconds < 86400:
        return f"{seconds // 3600}h ago"
    if seconds < 604800:
        return f"{seconds // 86400}d ago"
    return f"{seconds // 604800}w ago"


def message_text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            item.get("text", "") for item in content
            if isinstance(item, dict) and item.get("type") == "text"
        )
    return ""

class ConfirmationModal(ModalScreen):
    """A modal screen for tool confirmations."""
    BINDINGS = [("escape", "dismiss('cancel')", "Cancel")]
    def __init__(self, confirmations: list):
        super().__init__()
        self.confirmations = confirmations

    def compose(self) -> ComposeResult:
        count = len(self.confirmations)
        title = "Confirmation Needed" if count == 1 else f"{count} Actions Need Confirmation"
        
        with Grid(id="modal-container"):
            yield Label(title, id="modal-title")
            
            with Vertical(id="modal-actions-list"):
                for i, p in enumerate(self.confirmations):
                    yield Label(f"{i+1}. {p['action']} → {p['path']}", classes="modal-action-item", markup=False)
            
            with Horizontal(id="modal-buttons"):
                if count == 1:
                    yield Button("Approve", variant="success", id="approve")
                    yield Button("Background", variant="primary", id="background")
                    yield Button("Deny", variant="error", id="deny")
                else:
                    yield Button("Approve All", variant="success", id="approve_all")
                    yield Button("Deny All", variant="error", id="deny_all")
                    yield Button("Cancel", id="cancel")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id)

class ChatPanel(Static):
    """The panel for chat interaction."""
    def compose(self) -> ComposeResult:
        yield WelcomeCard(id="welcome-card")
        yield ChatWidget(id="chat-widget")
        with Vertical(id="composer"):
            yield CommandMenu(id="command-menu")
            with Horizontal(id="prompt-row"):
                yield Static("›", id="prompt-chevron")
                yield UserInput(placeholder='Try "edit <filepath> to ..."', id="user-input")
        yield Static("", id="agent-status", markup=False)

class WorkPanel(Static):
    """The panel for work/code display."""
    def compose(self) -> ComposeResult:
        yield Static("Operations  ·  ctrl+b to close", id="work-title")
        yield WorkWidget(id="work-widget")
        yield LogWidget(id="log-widget")
        yield StopwatchWidget(id="work-stopwatch")
        yield TimerWidget(id="work-timer")

def format_tool_call_for_chat(name: str, args: dict) -> str:
    """Format an invoked tool call cleanly matching Claude Code terminal style."""
    if name == "read_file":
        path = args.get("path", "unknown")
        return f"[#d58a68]●[/#d58a68] Read([bold #e5e5df]{path}[/bold #e5e5df])"
    elif name == "write_file":
        path = args.get("path", "unknown")
        return f"[#d58a68]●[/#d58a68] Write([bold #e5e5df]{path}[/bold #e5e5df])"
    elif name == "edit_file":
        path = args.get("path", "unknown")
        return f"[#d58a68]●[/#d58a68] Edit([bold #e5e5df]{path}[/bold #e5e5df])"
    elif name == "run_bash":
        cmd = args.get("command", "").strip()
        if len(cmd) > 90:
            cmd = cmd[:87] + "..."
        return f"[#d58a68]●[/#d58a68] Bash([bold #e5e5df]{cmd}[/bold #e5e5df])"
    elif name == "search_in_file":
        path = args.get("path", "unknown")
        pattern = args.get("pattern", "")
        return f"[#d58a68]●[/#d58a68] Search([bold #e5e5df]{pattern}[/bold #e5e5df] in {path})"
    elif name == "find_files":
        pattern = args.get("pattern", "")
        path = args.get("path", ".")
        return f"[#d58a68]●[/#d58a68] FindFiles([bold #e5e5df]{pattern}[/bold #e5e5df] in {path})"
    elif name == "list_dir":
        path = args.get("path", ".")
        return f"[#d58a68]●[/#d58a68] List([bold #e5e5df]{path}[/bold #e5e5df])"
    elif name == "spawn_worker":
        role = args.get("role", "worker")
        obj = args.get("objective", "")
        if len(obj) > 60:
            obj = obj[:57] + "..."
        return f"[#d58a68]●[/#d58a68] Worker([bold #e5e5df]{role}[/bold #e5e5df]: {obj})"
    else:
        clean_name = name.replace("_", " ").title().replace(" ", "")
        args_summary = ", ".join(f"{k}={v}" for k, v in list(args.items())[:2]) if args else ""
        if len(args_summary) > 60:
            args_summary = args_summary[:57] + "..."
        return f"[#d58a68]●[/#d58a68] {clean_name}([bold #e5e5df]{args_summary}[/bold #e5e5df])"


def format_tool_completed_for_chat(name: str, args: dict, result: str, success: bool = True) -> str:
    """Combine tool call and execution result with tree branching matching Claude Code terminal style."""
    dot_color = "#a6b58a" if success else "#d77b70"

    if name == "read_file":
        path = args.get("path", "unknown")
        call_sig = f"Read([bold #e5e5df]{path}[/bold #e5e5df])"
    elif name == "write_file":
        path = args.get("path", "unknown")
        call_sig = f"Write([bold #e5e5df]{path}[/bold #e5e5df])"
    elif name == "edit_file":
        path = args.get("path", "unknown")
        call_sig = f"Edit([bold #e5e5df]{path}[/bold #e5e5df])"
    elif name == "run_bash":
        cmd = args.get("command", "").strip()
        if len(cmd) > 90:
            cmd = cmd[:87] + "..."
        call_sig = f"Bash([bold #e5e5df]{cmd}[/bold #e5e5df])"
    elif name == "search_in_file":
        path = args.get("path", "unknown")
        pattern = args.get("pattern", "")
        call_sig = f"Search([bold #e5e5df]{pattern}[/bold #e5e5df] in {path})"
    elif name == "find_files":
        pattern = args.get("pattern", "")
        path = args.get("path", ".")
        call_sig = f"FindFiles([bold #e5e5df]{pattern}[/bold #e5e5df] in {path})"
    elif name == "list_dir":
        path = args.get("path", ".")
        call_sig = f"List([bold #e5e5df]{path}[/bold #e5e5df])"
    elif name == "spawn_worker":
        role = args.get("role", "worker")
        obj = args.get("objective", "")
        if len(obj) > 60:
            obj = obj[:57] + "..."
        call_sig = f"Worker([bold #e5e5df]{role}[/bold #e5e5df]: {obj})"
    else:
        clean_name = name.replace("_", " ").title().replace(" ", "")
        args_summary = ", ".join(f"{k}={v}" for k, v in list(args.items())[:2]) if args else ""
        if len(args_summary) > 60:
            args_summary = args_summary[:57] + "..."
        call_sig = f"{clean_name}([bold #e5e5df]{args_summary}[/bold #e5e5df])"

    call_line = f"[{dot_color}]●[/{dot_color}] {call_sig}"

    res_str = (result or "").strip()
    if not success or "error" in res_str.lower():
        lines = res_str.splitlines() or ["Error occurred"]
        first_err = lines[0]
        if len(first_err) > 90:
            first_err = first_err[:87] + "..."
        res_tree = f"  [#d77b70]└ {first_err}[/#d77b70]"
        if len(lines) > 1 and lines[1].strip():
            second_err = lines[1].strip()
            if len(second_err) > 80:
                second_err = second_err[:77] + "..."
            res_tree += f"\n    [#d77b70]└── {second_err}[/#d77b70]"
    else:
        if name == "read_file":
            line_count = len(res_str.splitlines())
            res_tree = f"  [#92928b]└ Read {line_count} lines[/#92928b]"
        elif name == "write_file":
            line_count = len(args.get("content", "").splitlines()) if args.get("content") else len(res_str.splitlines())
            res_tree = f"  [#92928b]└ Wrote {line_count} lines[/#92928b]"
        elif name == "edit_file":
            res_tree = f"  [#92928b]└ Edited {args.get('path', 'file')}[/#92928b]"
        elif name == "run_bash":
            first_line = res_str.splitlines()[0] if res_str else "Done"
            if len(first_line) > 80:
                first_line = first_line[:77] + "..."
            res_tree = f"  [#92928b]└ {first_line}[/#92928b]"
        elif name == "search_in_file":
            match_count = len(res_str.splitlines())
            res_tree = f"  [#92928b]└ Found {match_count} matches[/#92928b]"
        else:
            first_line = res_str.splitlines()[0] if res_str else "Done"
            if len(first_line) > 80:
                first_line = first_line[:77] + "..."
            res_tree = f"  [#92928b]└ {first_line}[/#92928b]"

    return f"{call_line}\n{res_tree}"


def format_worker_card(role: str, objective: str, status_msg: str) -> str:
    """Format worker launch information cleanly matching Claude Code terminal style."""
    obj = objective.strip()
    if len(obj) > 80:
        obj = obj[:77] + "..."
    status = status_msg.strip()
    return f"[#d58a68]●[/#d58a68] Worker([bold #e5e5df]{role}[/bold #e5e5df]: {obj})\n  [#92928b]└ {status}[/#92928b]"


def tool_gist(name: str, args: dict) -> str:
    """Return a concise, human-readable gist of tool execution."""
    if name == "read_file":
        path = args.get("path", "file")
        return f"Reading {path}..."
    elif name == "write_file":
        path = args.get("path", "file")
        return f"Writing {path}..."
    elif name == "edit_file":
        path = args.get("path", "file")
        return f"Editing {path}..."
    elif name == "run_bash":
        cmd = args.get("command", "").strip()
        if len(cmd) > 35:
            cmd = cmd[:32] + "..."
        return f"Running {cmd}..."
    elif name == "search_in_file":
        path = args.get("path", "file")
        return f"Searching in {path}..."
    elif name == "find_files":
        pattern = args.get("pattern", "")
        return f"Finding files: {pattern}..."
    elif name == "list_dir":
        return f"Listing {args.get('path', '.')}..."
    elif name == "spawn_worker":
        role = args.get("role", "worker")
        return f"Starting worker: {role}..."
    else:
        clean = name.replace("_", " ")
        return f"Executing {clean}..."


class AgenticIDE(App):
    """A quiet terminal workspace with an optional operations panel."""
    TITLE = "Ciel Code"
    CSS_PATH = "tui.tcss"
    ENABLE_COMMAND_PALETTE = False
    BINDINGS = [
        Binding("ctrl+q", "quit", "Quit", show=False),
        Binding("ctrl+b", "toggle_panel", "Work panel", show=False, priority=True),
        Binding("ctrl+g", "workers", "Workers", show=False, priority=True),
        Binding("escape", "close_panel", "Close panel", show=False),
    ]

    def __init__(self, user_id: int = 1, session_manager=None, **kwargs):
        super().__init__(**kwargs)
        self.user_id = user_id
        self.session_manager = session_manager
        self.busy = False
        self._history_visible = False
        self._launch_pending = False
        self.register_theme(Theme(
            name="yolo-terminal", primary="#d58a68", secondary="#b17b60",
            accent="#d58a68", foreground="#e5e5df", background="#1e1f1c",
            surface="#1e1f1c", panel="#262622", success="#a6b58a",
            warning="#d5b478", error="#d77b70", dark=True,
        ))
        self.theme = "yolo-terminal"

    def on_mount(self) -> None:
        if self.session_manager is None:
            self.session_manager = SessionManager()
        self.session = self.session_manager.get_or_create(self.user_id)
        # Default TUI to YOLO mode for power users
        self.session.yolo_mode = True
        self.screen.set_class(self.size.width < 72, "narrow")
        card = self.query_one(WelcomeCard)
        card.display_name = os.getenv("YOLO_DISPLAY_NAME") or getpass.getuser().capitalize()
        card.model = self.session.llm_model or agent.router.config.model or "No model configured"
        card.directory = str(Path.cwd())
        try:
            package = json.loads((Path(__file__).parent / "desktop" / "package.json").read_text())
            card.version = package.get("version", "")
        except (OSError, ValueError):
            card.version = ""
        self.refresh_dashboard()
        self.set_interval(2.0, self.refresh_dashboard)
        self.query_one(UserInput).focus()

    def on_resize(self, event: events.Resize) -> None:
        self.screen.set_class(event.size.width < 72, "narrow")

    @staticmethod
    def _is_widget_attached(widget, screen) -> bool:
        if widget is None or not getattr(widget, "is_attached", False):
            return False
        if widget is screen:
            return True
        parent = getattr(widget, "parent", None)
        return parent is not None and getattr(parent, "is_attached", False)

    def _sanitize_mouse_state(self, event: events.MouseEvent) -> bool:
        """Prune detached widgets from the compositor before Textual forwards a mouse event.

        Markdown streaming updates remove child widgets (such as table cells) before the
        next layout reflow, and Textual's DOMNode.visible returns True when parent is None.
        """
        screen = self.screen
        if getattr(self, "_mouse_down_widget", None) is not None:
            if not self._is_widget_attached(self._mouse_down_widget, screen):
                self._mouse_down_widget = None

        select_state = getattr(screen, "_select_state", None)
        if select_state is not None:
            start = getattr(select_state, "start", None)
            end = getattr(select_state, "end", None)
            start_ok = (
                start is not None
                and self._is_widget_attached(getattr(start, "container", None), screen)
                and (start.content_widget is None or self._is_widget_attached(start.content_widget, screen))
            )
            end_ok = (
                end is None
                or (
                    self._is_widget_attached(getattr(end, "container", None), screen)
                    and (end.content_widget is None or self._is_widget_attached(end.content_widget, screen))
                )
            )
            if not (start_ok and end_ok):
                screen._select_state = None
                screen._selecting = False

        compositor = getattr(screen, "_compositor", None)
        if compositor is not None:
            for map_attr in ("_full_map", "_visible_map"):
                comp_map = getattr(compositor, map_attr, None)
                if comp_map:
                    detached = [w for w in comp_map if not self._is_widget_attached(w, screen)]
                    if detached:
                        for w in detached:
                            comp_map.pop(w, None)
                            compositor.widgets.discard(w)
                        compositor._layers = None
                        compositor._visible_widgets = None
                        compositor._layers_visible = None
            layers_visible = getattr(compositor, "_layers_visible", None)
            if layers_visible is not None and any(
                not self._is_widget_attached(entry[0], screen)
                for row in layers_visible
                for entry in row
            ):
                compositor._layers_visible = [
                    [entry for entry in row if self._is_widget_attached(entry[0], screen)]
                    for row in layers_visible
                ]

        select_widget, _ = screen.get_widget_and_offset_at(event.x, event.y)
        if select_widget is not None and not self._is_widget_attached(select_widget, screen):
            screen._select_state = None
            screen._selecting = False
            return False
        return True

    async def on_event(self, event: events.Event) -> None:
        if isinstance(event, events.MouseEvent) and not event.is_forwarded:
            if not self._sanitize_mouse_state(event):
                return
            try:
                await super().on_event(event)
            except AttributeError:
                self.screen._select_state = None
                self.screen._selecting = False
            return
        await super().on_event(event)

    def action_toggle_panel(self) -> None:
        self.screen.toggle_class("show-work")
        if self.screen.has_class("show-work"):
            self.refresh_dashboard()
        else:
            self.query_one(UserInput).focus()

    def action_close_panel(self) -> None:
        self.screen.remove_class("show-work")
        self.query_one(UserInput).focus()

    def refresh_dashboard(self) -> None:
        tasks = database_ops.list_background_tasks(user_id=self.session.user_id)
        card = self.query_one(WelcomeCard)
        card.mode = "YOLO mode" if self.session.yolo_mode else "Safe mode"
        activities = [(activity_age(created), objective) for _, objective, _, created in tasks]
        if not activities:
            prompts = [
                message_text(message.get("content"))
                for message in self.session.message_history if message.get("role") == "user"
            ]
            activities = [("earlier", prompt) for prompt in reversed(prompts[-4:]) if prompt]
        card.activities = activities[:4]
        card.refresh()
        if not self.screen.has_class("show-work"):
            return
        work_widget = self.query_one(WorkWidget)
        work_widget.update_health(monitoring.build_health_payload(self.session))
        work_widget.update_background_tasks(tasks)
        self.query_one(LogWidget).update_logs(str(YOLO_LOG_FILE))

    def show_conversation(self) -> None:
        self.query_one("#chat-panel").add_class("has-messages")

    def show_notice(self, text: str) -> None:
        self.show_conversation()
        self.query_one(ChatWidget).append_message("system", text)

    def on_input_changed(self, event: UserInput.Changed) -> None:
        if event.input.id != "user-input":
            return
        menu = self.query_one(CommandMenu)
        commands = matching_commands(event.value)
        # Exact commands come first so Enter on /agent never opens /agents.
        commands.sort(key=lambda command: command.name != event.value.lower())
        menu.commands = commands
        menu.selected = 0
        menu.display = bool(commands)
        menu.styles.height = min(6, len(commands)) + 3
        menu.styles.offset = (0, -menu.styles.height.value)
        menu.refresh()

    def command_menu_visible(self) -> bool:
        menu = self.query_one(CommandMenu)
        return menu.display and bool(menu.commands)

    def move_command_selection(self, delta: int) -> None:
        menu = self.query_one(CommandMenu)
        menu.selected = (menu.selected + delta) % len(menu.commands)
        menu.refresh()

    def close_command_menu(self) -> None:
        self.query_one(CommandMenu).display = False

    def complete_command(self, submit: bool = False) -> bool:
        menu = self.query_one(CommandMenu)
        command = menu.commands[menu.selected]
        user_input = self.query_one(UserInput)
        requires_args = command.name in {"/agent", "/mode"}
        user_input.value = command.name + (" " if requires_args or not submit else "")
        user_input.cursor_position = len(user_input.value)
        self.close_command_menu()
        return not requires_args

    def action_workers(self) -> None:
        if not isinstance(self.screen, (WorkerManager, WorkerLaunchConfirmation, ConfirmationModal)):
            self.close_command_menu()
            self.push_screen(WorkerManager(self.session.user_id), self._worker_manager_result)

    def _worker_manager_result(self, request: dict | None) -> None:
        if request:
            self.run_worker(self.launch_subagent(**request), name="launch-subagent")
        else:
            self.query_one(UserInput).focus()

    async def launch_subagent(self, role: str, objective: str, model: str | None = None) -> None:
        if self._launch_pending:
            self.show_notice("A worker launch is already awaiting a decision.")
            return
        self._launch_pending = True
        try:
            if not self.session.yolo_mode:
                approved = await self.push_screen_wait(WorkerLaunchConfirmation(role, objective))
                if not approved:
                    self.show_notice("Worker launch cancelled.")
                    return
            result = await team_ops.spawn_worker(
                user_id=self.session.user_id, role=role, objective=objective,
                model=model or self.session.llm_model,
            )
            self.show_conversation()
            self._history_visible = True
            card = format_worker_card(role, objective, result)
            self.query_one(ChatWidget).append_message("worker", card)
            self.refresh_dashboard()
        except Exception as exc:
            self.show_notice(f"Could not start the worker: {exc}")
        finally:
            self._launch_pending = False
            self.query_one(UserInput).focus()

    def handle_worker_command(self, argument: str) -> None:
        parts = argument.split()
        if not parts or parts[0] == "open":
            self.action_workers()
        elif len(parts) == 2 and parts[0] == "stop":
            result = (
                team_ops.cancel_all_workers(self.session.user_id)
                if parts[1] == "all"
                else team_ops.cancel_worker(self.session.user_id, parts[1])
            )
            self.show_notice(result)
            self.refresh_dashboard()
        elif len(parts) == 1:
            record = database_ops.read_worker_task(self.session.user_id, parts[0])
            if record:
                # Fenced text preserves tool output instead of interpreting it
                # as a second set of Markdown instructions or UI widgets.
                detail = worker_details(record)
                fence = "`" * (max((len(run) for run in __import__('re').findall(r"`+", detail)), default=2) + 1)
                self.show_notice(f"{fence}text\n{detail}\n{fence}")
            else:
                self.show_notice("Worker not found in this user's session.")
        else:
            self.show_notice("Use `/workers`, `/workers <id>`, or `/workers stop <id|all>`.")

    async def handle_command(self, prompt: str) -> bool:
        if not prompt.startswith("/"):
            return False
        parts = prompt.split(maxsplit=1)
        command = parts[0].lower()
        argument = parts[1] if len(parts) > 1 else ""
        if command in {"/quit", "/exit"}:
            self.exit()
        elif command == "/help":
            self.show_notice(command_help())
        elif command == "/agents":
            self.action_workers()
        elif command == "/agent":
            try:
                role, objective = parse_agent_request(argument)
            except ValueError as exc:
                self.show_notice(str(exc))
            else:
                self.run_worker(self.launch_subagent(role, objective), name="launch-subagent")
        elif command == "/workers":
            self.handle_worker_command(argument)
        elif command == "/todos":
            from tools.todo_ops import todo_read
            self.show_notice(todo_read())
        elif command == "/questions":
            from tools.interaction_ops import get_pending_questions
            pending = get_pending_questions()
            if not pending:
                self.show_notice("No pending clarifying questions.")
            else:
                lines = ["**Pending Clarifying Questions**", ""]
                for idx, q in enumerate(pending, 1):
                    lines.append(f"{idx}. **{q.get('question', '')}**")
                    for opt_idx, opt in enumerate(q.get("options", []), 1):
                        lines.append(f"   - [{opt_idx}] {opt}")
                self.show_notice("\n".join(lines))
        elif command == "/work":
            self.action_toggle_panel()
        elif command == "/mode":
            mode = argument.strip().lower()
            if mode not in {"safe", "yolo"}:
                self.show_notice("Use `/mode safe` for action approvals or `/mode yolo` for autonomous execution.")
            else:
                self.session.yolo_mode = mode == "yolo"
                self.session.mark_dirty()
                self.session_manager.save(self.user_id)
                self.refresh_dashboard()
                self.show_notice(f"Switched to **{mode.upper()} mode**.")
        elif command == "/clear":
            chat = self.query_one(ChatWidget)
            chat.end_live_message()
            await chat.query_one("#message-container").remove_children()
            self.query_one("#chat-panel").remove_class("has-messages")
            self._history_visible = False
            self.refresh_dashboard()
        elif command == "/resume":
            if self._history_visible:
                self.show_notice("The conversation is already open.")
            else:
                history = [
                    (message["role"], message_text(message.get("content")))
                    for message in self.session.message_history
                    if message.get("role") in {"user", "assistant"}
                    and message_text(message.get("content"))
                    and not message_text(message.get("content")).startswith("[CONVERSATION_SUMMARY]")
                ]
                if history:
                    self.show_conversation()
                    for role, content in history[-80:]:
                        self.query_one(ChatWidget).append_message(role, content)
                    self.query_one(ChatWidget).end_live_message()
                    self._history_visible = True
                else:
                    self.show_notice("No saved conversation yet. Type a request to begin.")
        else:
            self.show_notice(f"Unknown command `{command}`. Use `/help` to see available commands.")
        return True

    async def on_input_submitted(self, event: UserInput.Submitted) -> None:
        # Input.Submitted also bubbles from the operations panel's timer.
        if event.input.id != "user-input":
            return
        event.stop()
        prompt = event.value.strip()
        if not prompt or self.busy:
            return
        event.input.value = ""
        self.close_command_menu()
        if await self.handle_command(prompt):
            return
        self.busy = True
        self.show_conversation()
        self._history_visible = True
        event.input.disabled = True
        chat_widget = self.query_one(ChatWidget)
        chat_widget.append_message("user", prompt)
        chat_widget.show_loading()
        
        # Run agent in background
        self.run_worker(self.run_agent(prompt))

    async def run_agent(self, prompt: str) -> None:
        chat_widget = self.query_one(ChatWidget)
        work_widget = self.query_one(WorkWidget)
        user_input = self.query_one(UserInput)
        last_streamed_content = ""
        active_tool_calls: dict[str, tuple[ChatMessage, str, dict]] = {}
        
        async def signal_handler(msg: str):
            nonlocal last_streamed_content
            import threading
            is_main_thread = self._thread_id == threading.get_ident()
            
            if msg.startswith(agent.TUIMessage.STREAM + ":"):
                content = msg[len(agent.TUIMessage.STREAM) + 1:]
                last_streamed_content = content
                if is_main_thread:
                    chat_widget.hide_loading()
                    await chat_widget.update_live_message(content)
                else:
                    # BUG-29 fix: update_live_message is async, wrap with ensure_future
                    def update_stream(c=content):
                        chat_widget.hide_loading()
                        asyncio.ensure_future(chat_widget.update_live_message(c))
                    self.call_from_thread(update_stream)
            elif msg.startswith(agent.TUIMessage.STREAM_END + ":") or msg.startswith("__STREAM_END__:"):
                if is_main_thread:
                    chat_widget.hide_loading()
                    chat_widget.end_live_message()
                else:
                    def end_stream():
                        chat_widget.hide_loading()
                        chat_widget.end_live_message()
                    self.call_from_thread(end_stream)
            elif msg.startswith(agent.TUIMessage.THINK + ":"):
                content = msg[len(agent.TUIMessage.THINK) + 1:]
                think_display = "[#92928b]∴ Thinking...[/#92928b]"
                if is_main_thread:
                    chat_widget.show_loading("Reasoning...")
                    await chat_widget.update_live_thinking(think_display)
                else:
                    def update_think(td=think_display):
                        chat_widget.show_loading("Reasoning...")
                        asyncio.ensure_future(chat_widget.update_live_thinking(td))
                    self.call_from_thread(update_think)
            elif msg.startswith(agent.TUIMessage.THINK_END + ":") or msg.startswith("__THINK_END__:"):
                if is_main_thread:
                    chat_widget.end_live_thinking()
                else:
                    self.call_from_thread(chat_widget.end_live_thinking)
            elif msg.startswith(agent.TUIMessage.TOOL_CALL + ":"):
                data = json.loads(msg[len(agent.TUIMessage.TOOL_CALL) + 1:])
                call_id = data.get("id")
                call_text = format_tool_call_for_chat(data["name"], data.get("args") or {})
                gist = tool_gist(data["name"], data.get("args") or {})
                
                if is_main_thread:
                    work_widget.update_tool(data["name"], data.get("args") or {})
                    if call_text:
                        msg_widget = chat_widget.append_message("tool", call_text)
                        if call_id:
                            active_tool_calls[call_id] = (msg_widget, data["name"], data.get("args") or {})
                    chat_widget.show_loading(gist)
                else:
                    self.call_from_thread(work_widget.update_tool, data["name"], data.get("args") or {})
                    def update_chat():
                        if call_text:
                            msg_widget = chat_widget.append_message("tool", call_text)
                            if call_id:
                                active_tool_calls[call_id] = (msg_widget, data["name"], data.get("args") or {})
                        chat_widget.show_loading(gist)
                    self.call_from_thread(update_chat)
            elif msg.startswith(agent.TUIMessage.TOOL_RESULT + ":"):
                data = json.loads(msg[len(agent.TUIMessage.TOOL_RESULT) + 1:])
                call_id = data.get("id")
                
                if is_main_thread:
                    chat_widget.show_loading("Processing tool result...")
                    if call_id and call_id in active_tool_calls:
                        msg_widget, tool_name, tool_args = active_tool_calls.pop(call_id)
                        res_text = format_tool_completed_for_chat(
                            tool_name, tool_args, data.get("result", ""), data.get("success", True)
                        )
                        asyncio.ensure_future(msg_widget.update_text(res_text))
                    else:
                        res_text = format_tool_completed_for_chat(
                            data["name"], {}, data.get("result", ""), data.get("success", True)
                        )
                        chat_widget.append_message("tool", res_text)
                else:
                    def update_res():
                        chat_widget.show_loading("Processing tool result...")
                        if call_id and call_id in active_tool_calls:
                            msg_widget, tool_name, tool_args = active_tool_calls.pop(call_id)
                            res_text = format_tool_completed_for_chat(
                                tool_name, tool_args, data.get("result", ""), data.get("success", True)
                            )
                            asyncio.ensure_future(msg_widget.update_text(res_text))
                        else:
                            res_text = format_tool_completed_for_chat(
                                data["name"], {}, data.get("result", ""), data.get("success", True)
                            )
                            chat_widget.append_message("tool", res_text)
                    self.call_from_thread(update_res)
            elif msg.startswith(agent.TUIMessage.STATUS + ":"):
                status = msg[len(agent.TUIMessage.STATUS) + 1:].strip()
                if is_main_thread:
                    self.query_one("#agent-status", Static).update(status)
                    if status:
                        chat_widget.show_loading(status)
                else:
                    def update_status(st=status):
                        self.query_one("#agent-status", Static).update(st)
                        if st:
                            chat_widget.show_loading(st)
                    self.call_from_thread(update_status)

        current_prompt = prompt
        approval = None
        
        try:
            while True:
                try:
                    if approval is not None:
                        response = await agent.resolve_confirmations(
                            self.session, self.session.user_id,
                            signal_handler=signal_handler, confirm_all=approval,
                            memory_service=self.session_manager.memory,
                        )
                    else:
                        response = await agent.run_agent_turn(
                            current_prompt, self.session,
                            signal_handler=signal_handler,
                            memory_service=self.session_manager.memory,
                        )
                    # Providers can return errors or final text without a
                    # stream event. Keep those visible without duplicating
                    # responses that were already streamed.
                    if response and response != last_streamed_content:
                        chat_widget.append_message("assistant", response)
                    self.session_manager.save(self.user_id)
                    break
                except agent.PendingConfirmationError:
                    # session.pending_confirmations now contains ALL of them.
                    pending_list = list(self.session.pending_confirmations)
                    modal = ConfirmationModal(pending_list)
                    result = await self.push_screen_wait(modal)
                    approval = None
                    if result in {"approve", "approve_all"}:
                        approval = result == "approve_all"
                    elif result in {"deny", "deny_all"}:
                        await agent.deny_confirmations(self.session, deny_all=result == "deny_all")
                        current_prompt = None
                    elif result == "background":
                        await agent.deny_confirmations(self.session, deny_all=True)
                        # Background the whole mission
                        response = await agent.execute_tool_direct(
                            "run_background_mission",
                            {"objective": prompt},
                            self.session.user_id,
                            session=self.session
                        )
                        self.show_notice(response)
                        break
                    else:
                        await agent.deny_confirmations(self.session, deny_all=True)
                        self.show_notice("Action approval cancelled. No pending action was executed.")
                        break
        except Exception as exc:
            self.show_notice(f"The request could not finish: {exc}")
        finally:
            chat_widget.hide_loading()
            chat_widget.end_live_thinking()
            chat_widget.end_live_message()
            self.busy = False
            self.query_one("#agent-status", Static).update("")
            def reenable_input():
                user_input.disabled = False
                user_input.focus()
            
            import threading
            if self._thread_id == threading.get_ident():
                reenable_input()
            else:
                self.call_from_thread(reenable_input)

    def compose(self) -> ComposeResult:
        with Horizontal(id="main-container"):
            yield ChatPanel(id="chat-panel")
            yield WorkPanel(id="work-panel")

if __name__ == "__main__":
    app = AgenticIDE()
    app.run()

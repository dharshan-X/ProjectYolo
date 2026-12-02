import asyncio
import inspect
import os
from typing import Optional
from rich.text import Text
from textual import events
from textual.binding import Binding
from textual.app import ComposeResult
from textual.containers import Vertical, ScrollableContainer, Horizontal
from textual.widgets import Static, Markdown, Input, LoadingIndicator, Button, Label
from tools.base import format_log_line
from tui_commands import Command


class WelcomeCard(Static):
    """A terminal-cell welcome card with a light, dashed orange frame."""

    ACCENT = "#d58a68"
    MUTED = "#92928b"
    FOREGROUND = "#e5e5df"
    BORDER = "#b17b60"
    PIXELS = (
        "  #      #    ",
        " ###    ###  #",
        " ##########  #",
        "  # #  # #   #",
        "   ######   # ",
        "    ####  ##  ",
    )

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.display_name = ""
        self.version = ""
        self.model = ""
        self.mode = "YOLO mode"
        self.directory = ""
        self.activities: list[tuple[str, str]] = []

    def on_resize(self, event: events.Resize) -> None:
        self.styles.height = 14 if event.size.width >= 62 else 19
        self.refresh()

    @staticmethod
    def _fit(value: str | Text, width: int, center: bool = False) -> Text:
        text = value.copy() if isinstance(value, Text) else Text(value)
        text.truncate(max(0, width), overflow="ellipsis")
        if center:
            text.align("center", max(0, width))
        else:
            text.pad_right(max(0, width - text.cell_len))
        return text

    def _mascot(self) -> list[Text]:
        rows = []
        for top, bottom in zip(self.PIXELS[::2], self.PIXELS[1::2]):
            row = "".join(
                "█" if a == b == "#" else "▀" if a == "#" else "▄" if b == "#" else " "
                for a, b in zip(top, bottom)
            )
            rows.append(Text(row, style="#e8a4b8"))
        return rows

    def _identity_rows(self, width: int) -> list[Text]:
        rows = [Text("") for _ in range(12)]
        rows[2] = Text(f"Welcome back {self.display_name}!", style=self.FOREGROUND)
        rows[5:8] = self._mascot()
        model = Text(self.model.rsplit("/", 1)[-1], style=self.MUTED)
        model.truncate(max(1, width - len(self.mode) - 5), overflow="ellipsis")
        model.append(f" · {self.mode}")
        rows[10] = model
        path = self.directory
        if len(path) > width - 2:
            path = "…" + path[-max(1, width - 3):]
        rows[11] = Text(path, style=self.MUTED)
        return [self._fit(row, width, center=True) for row in rows]

    def _detail_rows(self, width: int) -> list[Text]:
        rows = [Text("") for _ in range(12)]
        rows[0] = Text("Recent activity", style=self.ACCENT)
        if self.activities:
            for index, (when, description) in enumerate(self.activities[:4], start=1):
                row = Text(f"{when:<8} ", style=self.MUTED)
                row.append(" ".join(description.split()), style=self.FOREGROUND)
                rows[index] = row
        else:
            rows[1] = Text("No recent activity yet", style=self.MUTED)
            rows[2] = Text("Your next idea starts here.", style=self.MUTED)
        rows[5] = Text("… /resume for more", style=self.MUTED)
        rows[7] = Text("What's new", style=self.ACCENT)
        rows[8] = Text("/agents to manage subagents", style=self.FOREGROUND)
        rows[9] = Text("/workers to inspect active tasks", style=self.FOREGROUND)
        rows[10] = Text("ctrl+b to toggle the work panel", style=self.FOREGROUND)
        rows[11] = Text("… /help for more", style=self.MUTED)
        return [self._fit(row, max(0, width - 2)) for row in rows]

    def render(self) -> Text:
        width = max(20, self.size.width)
        title = Text(" Ciel Code ", style=self.ACCENT)
        title.append(f"v{self.version} " if self.version else "", style=self.MUTED)
        title.truncate(width - 6)
        top = Text("╭╌╌╌╌", style=self.BORDER)
        top.append_text(title)
        top.append("╌" * max(0, width - top.cell_len - 1) + "╮", style=self.BORDER)
        lines = [top]
        if width >= 62:
            left_width = int((width - 3) * 0.47)
            right_width = width - left_width - 3
            identity = self._identity_rows(left_width)
            details = self._detail_rows(right_width)
            for index in range(12):
                line = Text("╎", style=self.BORDER)
                line.append_text(identity[index])
                if index == 6:
                    line.append("├" + "╌" * right_width + "┤", style=self.BORDER)
                else:
                    line.append("╎ ", style=self.BORDER)
                    line.append_text(details[index])
                    line.append(" ╎", style=self.BORDER)
                lines.append(line)
        else:
            # Preserve legibility on narrow terminals instead of squeezing
            # both columns into unreadable fragments.
            identity = self._identity_rows(width - 2)
            for index in (2, 5, 6, 7, 10, 11):
                line = Text("╎", style=self.BORDER)
                line.append_text(identity[index])
                line.append("╎", style=self.BORDER)
                lines.append(line)
            lines.append(Text("├" + "╌" * (width - 2) + "┤", style=self.BORDER))
            details = self._detail_rows(width - 2)
            for index in (0, 1, 2, 5, 6, 7, 8, 9, 10, 11):
                detail = details[index]
                if index == 6:
                    lines.append(Text("├" + "╌" * (width - 2) + "┤", style=self.BORDER))
                else:
                    line = Text("╎ ", style=self.BORDER)
                    line.append_text(detail)
                    line.append(" ╎", style=self.BORDER)
                    lines.append(line)
        lines.append(Text("╰" + "╌" * (width - 2) + "╯", style=self.BORDER))
        return Text("\n").join(lines)


class ChatMessage(Static):
    """A single chat message widget."""
    def __init__(self, role: str, content: str, streaming: bool = False, **kwargs):
        super().__init__(**kwargs)
        self.role = role
        self._content = content
        self._streaming = streaming
        self._rendered_text: Optional[str] = None
        self._update_lock = asyncio.Lock()

    def compose(self) -> ComposeResult:
        role_class = f"role-{self.role.lower()}"
        if self.role in {"tool", "thinking", "worker"}:
            text = self._content + (" ▋" if self._streaming else "")
            self._rendered_text = text
            yield Static(text, classes=f"message-content {role_class}", markup=True)
        elif self.role == "user":
            text = f"[bold #e5e5df]›[/bold #e5e5df] {self._content}"
            self._rendered_text = text
            yield Static(text, classes=f"message-content {role_class}", markup=True)
        else:
            text = self._content + (" ▋" if self._streaming else "")
            self._rendered_text = text
            yield Markdown(text, classes=f"message-content {role_class}")

    async def update_text(self, content: str, streaming: bool = False):
        self._content = content
        self._streaming = streaming
        # Serialize Markdown updates so overlapping calls cannot query/remove
        # MarkdownBlock nodes concurrently before Textual's internal lock runs.
        async with self._update_lock:
            text = self._content + (" ▋" if self._streaming else "")
            if text == self._rendered_text:
                return
            try:
                md = self.query_one(Markdown)
                self._rendered_text = text
                task = md.update(text)
                if inspect.isawaitable(task):
                    await task
                return
            except Exception:
                pass
            try:
                stat = self.query_one(".message-content", Static)
                self._rendered_text = text
                stat.update(text)
            except Exception:
                pass

class AsciiLoader(Static):
    """A clean terminal-native ASCII loader showing the gist of agent activity."""

    FRAMES = ("⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏")

    def __init__(self, message: str = "Thinking...", **kwargs):
        super().__init__(**kwargs)
        self.message = message
        self.frame_idx = 0
        self._timer = None

    def on_mount(self) -> None:
        self._timer = self.set_interval(0.08, self._advance)
        self.update_display()

    def on_unmount(self) -> None:
        if self._timer:
            self._timer.stop()
            self._timer = None

    def _advance(self) -> None:
        self.frame_idx = (self.frame_idx + 1) % len(self.FRAMES)
        self.update_display()

    def set_message(self, message: str) -> None:
        self.message = message
        self.update_display()

    def update_display(self) -> None:
        spinner = self.FRAMES[self.frame_idx]
        self.update(f"[bold #d58a68]{spinner}[/bold #d58a68] [#92928b]{self.message}[/#92928b]")


class ChatWidget(Vertical):
    """A widget to display a list of chat messages."""
    
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.last_assistant_msg: Optional[ChatMessage] = None
        self.last_thinking_msg: Optional[ChatMessage] = None
        self.loading_indicator: Optional[AsciiLoader] = None

    def compose(self) -> ComposeResult:
        with ScrollableContainer(id="message-list"):
            yield Vertical(id="message-container")

    def show_loading(self, message: str = "Thinking..."):
        if self.loading_indicator:
            self.loading_indicator.set_message(message)
        else:
            container = self.query_one("#message-container", Vertical)
            self.loading_indicator = AsciiLoader(message=message)
            container.mount(self.loading_indicator)
            self.loading_indicator.scroll_visible()

    def hide_loading(self):
        if self.loading_indicator:
            self.loading_indicator.remove()
            self.loading_indicator = None

    def append_message(self, role: str, content: str, streaming: bool = False) -> ChatMessage:
        self.hide_loading()
        container = self.query_one("#message-container", Vertical)
        new_msg = ChatMessage(role=role, content=content, streaming=streaming)
        container.mount(new_msg)
        new_msg.scroll_visible()
        if role == "assistant":
            self.last_assistant_msg = new_msg
        elif role == "thinking":
            self.last_thinking_msg = new_msg
        else:
            if role != "tool":
                self.last_assistant_msg = None
        return new_msg

    async def update_live_message(self, content: str):
        self.hide_loading()
        if self.last_assistant_msg is not None:
            await self.last_assistant_msg.update_text(content, streaming=True)
            self.last_assistant_msg.scroll_visible()
            await asyncio.sleep(0)
        else:
            self.append_message("assistant", content, streaming=True)
            await asyncio.sleep(0)

    def end_live_message(self):
        self.hide_loading()
        if self.last_assistant_msg is not None:
            msg = self.last_assistant_msg
            self.last_assistant_msg = None
            asyncio.ensure_future(msg.update_text(msg._content, streaming=False))

    async def update_live_thinking(self, content: str):
        self.hide_loading()
        if self.last_thinking_msg is not None:
            await self.last_thinking_msg.update_text(content, streaming=True)
            self.last_thinking_msg.scroll_visible()
            await asyncio.sleep(0)
        else:
            self.append_message("thinking", content, streaming=True)
            await asyncio.sleep(0)

    def end_live_thinking(self):
        if self.last_thinking_msg is not None:
            msg = self.last_thinking_msg
            self.last_thinking_msg = None
            asyncio.ensure_future(msg.update_text(msg._content, streaming=False))

class UserInput(Input):

    """A custom input widget for user prompts."""
    BINDINGS = [
        Binding("up", "command_previous", show=False),
        Binding("down", "command_next", show=False),
        Binding("tab", "command_complete", show=False),
        Binding("escape", "command_close", show=False),
    ]

    def check_action(self, action: str, parameters: tuple) -> bool | None:
        if action.startswith("command_"):
            return bool(getattr(self.app, "command_menu_visible", lambda: False)())
        return True

    def action_command_previous(self) -> None:
        self.app.move_command_selection(-1)

    def action_command_next(self) -> None:
        self.app.move_command_selection(1)

    def action_command_complete(self) -> None:
        self.app.complete_command()

    def action_command_close(self) -> None:
        self.app.close_command_menu()

    async def action_submit(self) -> None:
        if self.app.command_menu_visible() and not self.app.complete_command(submit=True):
            return
        await super().action_submit()


class CommandMenu(Static):
    """A keyboard-operated slash menu that stays above the prompt."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.commands: list[Command] = []
        self.selected = 0
        self.display = False

    def render(self) -> Text:
        start = max(0, self.selected - 5)
        lines = []
        for index in range(start, min(start + 6, len(self.commands))):
            command = self.commands[index]
            selected = index == self.selected
            line = Text("› " if selected else "  ")
            line.append(f"{command.name:<12}", style="#d58a68")
            line.append(command.description, style="#e5e5df" if selected else "#92928b")
            line.truncate(max(1, self.size.width - 2), overflow="ellipsis")
            if selected:
                line.stylize("on #3b3128")
            lines.append(line)
        lines.append(Text("  ↑/↓ select · Tab complete · Enter run · Esc close", style="#92928b"))
        return Text("\n").join(lines)

class WorkWidget(Vertical):
    """A widget to display agent activity and system health."""
    def compose(self) -> ComposeResult:
        yield Static("No tool running", id="current-tool", classes="work-subpanel")
        yield Static("Background Tasks", id="background-tasks", classes="work-subpanel")
        yield Static("System Health", id="system-health", classes="work-subpanel")

    def update_tool(self, tool_name: str, args: dict):
        tool_panel = self.query_one("#current-tool", Static)
        args_str = str(args)
        if len(args_str) > 25:
            args_str = args_str[:22] + "..."
        tool_panel.update(f"[b]Tool:[/b] {tool_name} [i]{args_str}[/i]")

    def update_background_tasks(self, tasks: list):
        tasks_panel = self.query_one("#background-tasks", Static)
        if not tasks:
            tasks_panel.update("[b]Tasks:[/b] None")
            return
        
        content = "[b]Tasks:[/b]\n"
        for task_id, objective, status, _created_at in tasks:
            content += f"- {task_id[:6]}: {objective[:12]} ({status})\n"
        tasks_panel.update(content.rstrip())

    def update_health(self, health: dict):
        health_panel = self.query_one("#system-health", Static)
        content = "[b]System Health:[/b]\n"
        content += f"LLM: {health.get('llm_provider')} ({health.get('model_name')})\n"
        content += f"Tokens: {health.get('total_tokens', 0)} | Tasks: {health.get('running_background_tasks')} | Crons: {health.get('active_crons')}"
        if health.get('db_error'):
            content += f"\nDB Error: {health.get('db_error')}"
        health_panel.update(content)

class LogWidget(Vertical):
    """A widget to display logs from agent_log.txt."""
    def compose(self) -> ComposeResult:
        yield Static("Log Activity", id="log-title")
        yield ScrollableContainer(Static("", id="log-content"), id="log-scroll")

    def update_logs(self, log_path: str):
        content_panel = self.query_one("#log-content", Static)
        try:
            if not os.path.exists(log_path):
                content_panel.update("Log file not found.")
                return
            
            with open(log_path, "r") as f:
                # Read last 50 lines for better context
                lines = f.readlines()
                last_lines = [format_log_line(line.strip()) for line in lines[-50:]]
                content_panel.update("\n".join(last_lines))
                # Auto-scroll to bottom
                self.query_one("#log-scroll").scroll_end(animate=False)
        except Exception as e:
            content_panel.update(f"Error reading logs: {e}")


import time

class StopwatchWidget(Static):
    """A stopwatch widget with lap-time recording."""
    
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.start_time = 0.0
        self.elapsed = 0.0
        self.running = False
        self.laps = []
        self.update_timer = None

    def on_mount(self) -> None:
        self.update_laps_display()

    def on_unmount(self) -> None:
        # Cancel the refresh interval so it doesn't outlive the widget
        # (leaked Textual timers keep firing on the event loop otherwise).
        if self.update_timer:
            self.update_timer.stop()
            self.update_timer = None

    def compose(self) -> ComposeResult:
        with Horizontal(classes="widget-header"):
            yield Label("Stopwatch", classes="widget-title")
            yield Label("00:00.00", id="stopwatch-display", classes="time-display")
        with Horizontal(classes="controls-row"):
            yield Button("Start", id="stopwatch-toggle", variant="success")
            yield Button("Lap", id="stopwatch-lap")
            yield Button("Reset", id="stopwatch-reset", variant="error")
        yield Static("", id="stopwatch-laps", classes="laps-display")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        button_id = event.button.id
        if button_id == "stopwatch-toggle":
            if not self.running:
                # Start
                self.running = True
                self.start_time = time.time() - self.elapsed
                event.button.label = "Pause"
                event.button.variant = "warning"
                self.update_timer = self.set_interval(0.05, self.update_display)
            else:
                # Pause
                self.running = False
                self.elapsed = time.time() - self.start_time
                event.button.label = "Resume"
                event.button.variant = "success"
                if self.update_timer:
                    self.update_timer.stop()
        elif button_id == "stopwatch-reset":
            self.running = False
            self.start_time = 0.0
            self.elapsed = 0.0
            self.laps = []
            if self.update_timer:
                self.update_timer.stop()
            self.query_one("#stopwatch-display", Label).update("00:00.00")
            toggle_btn = self.query_one("#stopwatch-toggle", Button)
            toggle_btn.label = "Start"
            toggle_btn.variant = "success"
            self.query_one("#stopwatch-laps", Static).update("No laps yet")
        elif button_id == "stopwatch-lap":
            if self.running or self.elapsed > 0:
                current_time = (time.time() - self.start_time) if self.running else self.elapsed
                self.laps.append(current_time)
                self.update_laps_display()

    def update_display(self) -> None:
        if self.running:
            current_time = time.time() - self.start_time
            self.query_one("#stopwatch-display", Label).update(self.format_time(current_time))

    def update_laps_display(self) -> None:
        laps_widget = self.query_one("#stopwatch-laps", Static)
        if not self.laps:
            laps_widget.display = False
            return
        
        laps_widget.display = True
        # Show recent laps, e.g. last 3
        lap_lines = []
        for i, lap_time in enumerate(reversed(self.laps)):
            lap_num = len(self.laps) - i
            lap_lines.append(f"Lap {lap_num:02d}: {self.format_time(lap_time)}")
        
        display_lines = lap_lines[:3]
        if len(lap_lines) > 3:
            display_lines.append("...")
        laps_widget.update("\n".join(display_lines))

    def format_time(self, seconds: float) -> str:
        mins = int(seconds // 60)
        secs = int(seconds % 60)
        centiseconds = int((seconds % 1) * 100)
        return f"{mins:02d}:{secs:02d}.{centiseconds:02d}"


class TimerWidget(Static):
    """A countdown timer widget."""
    
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.duration = 0  # remaining time in seconds
        self.running = False
        self.countdown_timer = None
        self.is_flashing = False
        self.flash_timer = None

    def on_unmount(self) -> None:
        # Cancel intervals so they don't outlive the widget (leaked Textual
        # timers keep firing on the event loop otherwise).
        if self.countdown_timer:
            self.countdown_timer.stop()
            self.countdown_timer = None
        if self.flash_timer:
            self.flash_timer.stop()
            self.flash_timer = None

    def compose(self) -> ComposeResult:
        with Horizontal(classes="widget-header"):
            yield Label("Timer", classes="widget-title")
            yield Label("00:00", id="timer-display", classes="time-display")
        with Horizontal(classes="controls-row"):
            yield Button("Start", id="timer-toggle", variant="success")
            yield Button("Reset", id="timer-reset", variant="error")
        with Horizontal(classes="presets-row"):
            yield Button("+10s", id="timer-add-10s", classes="btn-preset")
            yield Button("+1m", id="timer-add-1m", classes="btn-preset")
            yield Button("+5m", id="timer-add-5m", classes="btn-preset")
        yield Input(placeholder="Custom (e.g. 5:00)", id="timer-input")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        button_id = event.button.id
        if button_id == "timer-toggle":
            if self.duration <= 0:
                self.parse_input_time()
            
            if self.duration > 0:
                if not self.running:
                    self.running = True
                    event.button.label = "Pause"
                    event.button.variant = "warning"
                    self.countdown_timer = self.set_interval(1.0, self.decrement_timer)
                    self.stop_alarm()
                else:
                    self.running = False
                    event.button.label = "Resume"
                    event.button.variant = "success"
                    if self.countdown_timer:
                        self.countdown_timer.stop()
        elif button_id == "timer-reset":
            self.running = False
            self.duration = 0
            if self.countdown_timer:
                self.countdown_timer.stop()
            self.stop_alarm()
            self.update_display()
            toggle_btn = self.query_one("#timer-toggle", Button)
            toggle_btn.label = "Start"
            toggle_btn.variant = "success"
        elif button_id == "timer-add-10s":
            self.adjust_duration(10)
        elif button_id == "timer-add-1m":
            self.adjust_duration(60)
        elif button_id == "timer-add-5m":
            self.adjust_duration(300)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "timer-input":
            self.parse_input_time()
            event.input.value = ""

    def parse_input_time(self) -> None:
        val = self.query_one("#timer-input", Input).value.strip()
        if not val:
            return
        
        try:
            if ":" in val:
                parts = val.split(":")
                if len(parts) == 2:
                    m, s = int(parts[0]), int(parts[1])
                    self.duration = m * 60 + s
                elif len(parts) == 3:
                    h, m, s = int(parts[0]), int(parts[1]), int(parts[2])
                    self.duration = h * 3600 + m * 60 + s
            else:
                self.duration = int(val)
            
            self.stop_alarm()
            self.update_display()
        except ValueError:
            pass

    def adjust_duration(self, seconds: int) -> None:
        self.duration += seconds
        if self.duration < 0:
            self.duration = 0
        self.stop_alarm()
        self.update_display()

    def decrement_timer(self) -> None:
        if self.running and self.duration > 0:
            self.duration -= 1
            self.update_display()
            if self.duration == 0:
                self.running = False
                if self.countdown_timer:
                    self.countdown_timer.stop()
                toggle_btn = self.query_one("#timer-toggle", Button)
                toggle_btn.label = "Start"
                toggle_btn.variant = "success"
                self.trigger_alarm()

    def update_display(self) -> None:
        mins = self.duration // 60
        secs = self.duration % 60
        self.query_one("#timer-display", Label).update(f"{mins:02d}:{secs:02d}")

    def trigger_alarm(self) -> None:
        self.is_flashing = True
        self.flash_timer = self.set_interval(0.5, self.toggle_flash_class)

    def stop_alarm(self) -> None:
        self.is_flashing = False
        if self.flash_timer:
            self.flash_timer.stop()
            self.flash_timer = None
        self.remove_class("timer-ringing")

    def toggle_flash_class(self) -> None:
        if self.is_flashing:
            if "timer-ringing" in self.classes:
                self.remove_class("timer-ringing")
            else:
                self.add_class("timer-ringing")


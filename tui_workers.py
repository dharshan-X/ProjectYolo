"""Interactive, user-scoped worker monitor and inspection for the terminal UI."""

from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Label, OptionList, Static
from textual.widgets.option_list import Option

from tools import database_ops, team_ops


def worker_details(record: dict) -> str:
    status = record.get("status", "unknown")
    task_id = record.get("task_id", "")
    created = record.get("created_at", "")
    obj = record.get("objective", "")
    res = record.get("result")

    header = f"{task_id} · {status}" + (f" · created {created}" if created else "")
    lines = [
        header,
        "",
        "Objective:",
        f"  {obj}",
        "",
    ]
    if res:
        lines.extend(["Result:", f"  {res}", ""])
    else:
        lines.extend(["Result:", "  Worker is running or hasn't reported a final result yet.", ""])

    history = [
        message for message in record.get("history", [])
        if isinstance(message, dict) and message.get("role") in {"assistant", "tool"}
        and isinstance(message.get("content"), str) and message["content"].strip()
    ]
    if history:
        lines.append("Recent Activity:")
        for message in history[-8:]:
            label = message.get("name") or message["role"]
            content = message["content"].strip().replace("\n", " ")
            if len(content) > 120:
                content = content[:117] + "…"
            lines.append(f"  ● {label}: {content}")
    return "\n".join(lines)


class WorkerManager(ModalScreen):
    """Dedicated inspector for background workers and subagents."""

    BINDINGS = [
        ("escape", "dismiss(None)", "Close"),
        ("s", "stop", "Stop selected"),
        ("r", "refresh", "Refresh"),
    ]

    def __init__(self, user_id: int):
        super().__init__()
        self.user_id = user_id
        self.selected_id = None
        self._rows = None

    def compose(self) -> ComposeResult:
        with Vertical(id="worker-dialog"):
            yield Label("Workers & Subagents", id="worker-title")
            yield Static("Inspect active workers · Launch anytime with /agent <role> <task>", classes="worker-hint")
            yield OptionList(id="worker-list")
            with VerticalScroll(id="worker-details-scroll"):
                yield Static("Select a worker to inspect its progress and results.", id="worker-details", markup=False)
            with Horizontal(id="worker-toolbar"):
                yield Button("Stop worker", id="stop-worker", disabled=True)
                yield Button("Refresh", id="refresh-workers")
                yield Button("Close", id="close-workers")

    def on_mount(self) -> None:
        self.refresh_workers()
        self.set_interval(2.0, self.refresh_workers)
        self.query_one("#worker-list", OptionList).focus()

    def refresh_workers(self) -> None:
        rows = database_ops.list_worker_tasks(self.user_id)
        options = self.query_one("#worker-list", OptionList)
        if rows != self._rows:
            self._rows = rows
            options.clear_options()
            if rows:
                for record in rows:
                    label = Text(f"{record['task_id']}  ", style="#d58a68", no_wrap=True, overflow="ellipsis")
                    status_color = {
                        "completed": "#a6b58a",
                        "failed": "#d77b70",
                        "needs_help": "#d5b478",
                        "running": "#d58a68",
                    }.get(record["status"], "#92928b")
                    label.append(f"{record['status']:<11} ", style=status_color)
                    label.append(" ".join(record["objective"].split()), style="#e5e5df")
                    options.add_option(Option(label, id=record["task_id"]))
                ids = [record["task_id"] for record in rows]
                options.highlighted = ids.index(self.selected_id) if self.selected_id in ids else 0
                self.selected_id = ids[options.highlighted]
            else:
                options.add_option(Option("No workers active or recorded yet.", disabled=True))
                self.selected_id = None
        self.refresh_details()

    def refresh_details(self) -> None:
        record = database_ops.read_worker_task(self.user_id, self.selected_id) if self.selected_id else None
        self.query_one("#worker-details", Static).update(
            worker_details(record) if record else "Select a worker above to inspect its execution trace."
        )
        self.query_one("#stop-worker", Button).disabled = not record or record["status"] not in {"running", "needs_help"}

    def on_option_list_option_highlighted(self, event: OptionList.OptionHighlighted) -> None:
        self.selected_id = event.option.id
        self.refresh_details()

    def action_stop(self) -> None:
        if self.selected_id:
            team_ops.cancel_worker(self.user_id, self.selected_id)
            self.refresh_workers()

    def action_refresh(self) -> None:
        self.refresh_workers()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        if event.button.id == "close-workers":
            self.dismiss(None)
        elif event.button.id == "refresh-workers":
            self.refresh_workers()
        elif event.button.id == "stop-worker":
            self.action_stop()


class WorkerLaunchConfirmation(ModalScreen):
    BINDINGS = [("escape", "dismiss(False)", "Cancel")]

    def __init__(self, role: str, objective: str):
        super().__init__()
        self.role = role
        self.objective = objective

    def compose(self) -> ComposeResult:
        with Vertical(id="worker-launch-dialog"):
            yield Label("Start an autonomous worker?", classes="worker-section-title")
            yield Static(
                "Safe mode is active. This worker runs in YOLO mode and can change files "
                "and run tools without per-action approval.", markup=False,
            )
            with VerticalScroll(id="worker-launch-summary"):
                yield Static(f"Role: {self.role}\nTask: {self.objective}", markup=False)
            with Horizontal(classes="worker-confirm-buttons"):
                yield Button("Start worker", id="confirm-worker-launch", variant="primary")
                yield Button("Cancel", id="cancel-worker-launch")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self.dismiss(event.button.id == "confirm-worker-launch")

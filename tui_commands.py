"""Slash-command metadata shared by the TUI menu, help, and input parser."""

import shlex
from dataclasses import dataclass


@dataclass(frozen=True)
class Command:
    name: str
    description: str
    usage: str = ""


COMMANDS = (
    Command("/agents", "Open the worker monitor"),
    Command("/agent", "Launch a worker with a role and task", '<role> <task>'),
    Command("/workers", "List, inspect, or stop workers", "[open | id | stop <id|all>]"),
    Command("/todos", "View the active task checklist"),
    Command("/questions", "View pending clarifying questions"),
    Command("/resume", "Show the saved conversation"),
    Command("/work", "Toggle tools, tasks, logs, and timers"),
    Command("/mode", "Select action approval behavior", "safe|yolo"),
    Command("/clear", "Clear the screen, keeping session history"),
    Command("/help", "Show all commands"),
    Command("/quit", "Exit Ciel Code"),
)


def matching_commands(value: str) -> list[Command]:
    if not value.startswith("/") or any(char.isspace() for char in value):
        return []
    return [command for command in COMMANDS if command.name.startswith(value.lower())]


def command_help() -> str:
    lines = ["**Ciel Code commands**", ""]
    for command in COMMANDS:
        usage = f" {command.usage}" if command.usage else ""
        lines.append(f"`{command.name}{usage}` — {command.description}\n")
    lines.append(
        'Example: `/agent reviewer Review the latest diff and report bugs without editing files.`\n\n'
        'Quote roles with spaces: `/agent "Frontend developer" Implement the settings page.`\n\n'
        "Type `/` for the command menu. Use ↑/↓ to select, Tab to complete, and Enter to run. "
        "`Ctrl+B` toggles operations; `Ctrl+Q` exits. Workers run while this Ciel process stays open."
    )
    return "\n".join(lines)


def parse_agent_request(arguments: str) -> tuple[str, str]:
    """Parse one optionally quoted role, preserving the objective verbatim."""
    lexer = shlex.shlex(arguments, posix=True)
    lexer.whitespace_split = True
    lexer.commenters = ""
    role = lexer.get_token()
    if not role or not role.strip():
        raise ValueError('Use /agent <role> <task>. Example: /agent reviewer Check the git diff.')
    # shlex consumes the first token's separator; the remainder is task text,
    # not shell syntax, so apostrophes and quotes in the task stay untouched.
    objective = arguments[lexer.instream.tell():].strip()
    if not objective:
        raise ValueError('Provide a task after the role, for example: /agent reviewer Review the latest diff.')
    if len(role) > 100:
        raise ValueError("Keep the worker role under 100 characters.")
    return role, objective

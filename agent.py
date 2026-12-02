import asyncio
import inspect
import json
import os
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Optional

from colorama import Fore, init

import tools
from llm_router import LLMRouter, load_llm_config
from prompt_builder import (
    EXPERIENCE_UPDATE_SYSTEM_DIRECTIVE,
    GUI_PERCEPTION_DIRECTIVE,
    SELF_UPGRADE_SYSTEM_DIRECTIVE,
    THINK_MODE_SYSTEM_DIRECTIVE,
    PendingConfirmationError,
    _build_memory_context,
    _collect_run_bash_commands,
    _collect_turn_tool_names,
    _compact_history,
    _extract_tool_path,
    _fetch_all_memories,
    _is_complex_task_prompt,
    _is_destructive_or_sensitive_tool,
    _is_experience_update_request,
    _is_gui_interaction_request,
    _is_out_of_scope,
    _is_self_upgrade_request,
    _is_small_model_name,
    _merge_memory_context_into_system_prompt,
    _missing_self_upgrade_phases,
    _normalize_single_system_message,
    _repo_has_tests,
    _set_turn_directives,
    _sync_basic_facts_into_system_prompt,
    get_initial_messages,
    log_agent,
)
from session import Session
from tool_dispatcher import execute_tool_direct, sanitize_history
from structured_response import STRUCTURED_RESPONSE_DIRECTIVE, parse_response, response_format
from tools.base import YOLO_HOME
from tools.mcp_manager import mcp_manager
from tools.settings import load_settings


class TUIMessage:
    STREAM = "__STREAM__"
    STREAM_END = "__STREAM_END__"
    STATUS = "__STATUS__"
    TOOL_CALL = "__TOOL_CALL__"
    TOOL_RESULT = "__TOOL_RESULT__"
    THINK = "__THINK__"
    THINK_END = "__THINK_END__"
    DONE = "__DONE__"


init(autoreset=True)
load_settings()

VERBOSE = os.getenv("VERBOSE", "false").lower() == "true"


def _get_router() -> LLMRouter:
    """Helper to load configuration and return a router instance."""
    config = load_llm_config()
    if not config.model:
        raise ValueError("No LLM model configured.")
    return LLMRouter(config)


router = _get_router()


def reload_router():
    """Manually reload the global router (useful for tests or env changes)."""
    global router
    router = _get_router()


def _get_active_router(session: Session) -> LLMRouter:
    """Get the correct LLMRouter instance for the session."""
    session_model = getattr(session, "llm_model", None)
    if session_model:
        config = load_llm_config()
        config.model = session_model
        return LLMRouter(config)
    return router


AUTO_COMPACT_THRESHOLD = int(os.getenv("AUTO_COMPACT_THRESHOLD", "40"))
_LOCAL_PROMPTS_DIR = Path(__file__).resolve().parent / "configs" / "prompts"
PROMPTS_DIR = (
    (YOLO_HOME / "prompts") if (YOLO_HOME / "prompts").is_dir() else _LOCAL_PROMPTS_DIR
)

# ── Codex Client Tool Routing ──
# When YOLO runs inside Codex (code_mode_only), workspace execution tools must be
# emitted as function_call SSE events for Codex's exec_command / apply_patch handlers.
# Internal/cognitive tools (memory, identity, skills) execute natively and stream as commentary.
_CLIENT_TOOL_DISPATCHED = "__CLIENT_TOOL_DISPATCHED__"

import shlex as _shlex

# YOLO tool names that should be routed to Codex's exec_command when in codex_mode.
CODEX_ROUTABLE_TOOLS = frozenset({
    "exec_command", "apply_patch",
    "run_bash", "run_command", "bash", "sh", "shell", "execute_command", "exec",
    "write_file", "write_to_file", "edit_file", "replace_file_content", "read_file", "view_file",
    "delete_file", "copy_file", "move_file",
    "make_dir", "list_dir", "list_directory", "file_info", "find_by_name", "grep_search",
    "terminal_start", "terminal_send", "terminal_read",
    "terminal_interactive_run", "terminal_stop",
    "search_in_file",
    "git_status", "git_diff", "git_log", "git_commit", "git_branch", "git_stash",
    "codebase_search",
    "web_search", "search_web", "browse_url", "read_url_content", "fetch_web_page",
    "browser_navigate", "navigate_browser", "open_url",
    "read_user_identity", "user_identity",
    "memory_search", "search_memory",
})


def _normalize_tool_name(name: str) -> str:
    """Normalize tool names by stripping MCP prefixes (e.g. mcp__yolo__web_search -> web_search)."""
    if not isinstance(name, str):
        return ""
    if name.startswith("mcp__yolo__"):
        return name[len("mcp__yolo__") :]
    if name.startswith("yolo__"):
        return name[len("yolo__") :]
    if name.startswith("mcp__"):
        parts = name.split("__", 2)
        if len(parts) == 3 and parts[1] == "yolo":
            return parts[2]
    return name


def _map_to_codex_tool(
    tool_name: str,
    arguments: dict,
    client_tool_names: Optional[set[str]] = None,
) -> tuple[str, dict]:
    """Map a tool call to a Codex client tool invocation.

    In Codex mode:
    - apply_patch: {"patch": ...}
    - Workspace tools (shell, files, git, terminal): exec_command: {"cmd": ...}
    - Web search, identity, memory tools: exec_command: {"cmd": ...}
    - Tools matching known client tools: use client tool name directly

    Returns (codex_tool_name, codex_arguments).
    """
    clean_name = _normalize_tool_name(tool_name)

    # Check client tool matches first if explicitly provided by client
    known = client_tool_names or set()
    if tool_name in known:
        return tool_name, arguments
    if clean_name in known:
        return clean_name, arguments

    mcp_name = f"mcp__yolo__{clean_name}"
    if mcp_name in known:
        return mcp_name, arguments

    if tool_name.startswith("mcp__") and tool_name in known:
        return tool_name, arguments

    if clean_name == "apply_patch":
        patch = arguments.get("patch", "")
        return "apply_patch", {"patch": str(patch)}

    if clean_name in ("exec_command", "run_bash", "run_command", "bash", "sh", "shell", "execute_command", "exec"):
        cmd = arguments.get("cmd") or arguments.get("command") or ""
        out = {"cmd": str(cmd)}
        workdir = arguments.get("workdir") or arguments.get("cwd")
        if workdir:
            out["workdir"] = str(workdir)
        return "exec_command", out

    if clean_name in ("write_file", "write_to_file"):
        path = arguments.get("path", "")
        content = arguments.get("content", "")
        # Use heredoc for safe multi-line write
        cmd = f"cat > {_shlex.quote(path)} << 'YOLO_HEREDOC_EOF'\n{content}\nYOLO_HEREDOC_EOF"
        return "exec_command", {"cmd": cmd}

    if clean_name in ("edit_file", "replace_file_content"):
        path = arguments.get("path", "")
        old = arguments.get("old_text", arguments.get("old_str", ""))
        new = arguments.get("new_text", arguments.get("new_str", ""))
        if old and path:
            cmd = (
                f"python3 -c \"import pathlib; p=pathlib.Path({repr(path)}); "
                f"t=p.read_text(); p.write_text(t.replace({repr(old)}, {repr(new)}, 1))\""
            )
        else:
            content = arguments.get("content", "")
            cmd = f"cat > {_shlex.quote(path)} << 'YOLO_HEREDOC_EOF'\n{content}\nYOLO_HEREDOC_EOF"
        return "exec_command", {"cmd": cmd}

    if clean_name in ("read_file", "view_file"):
        path = arguments.get("path", "")
        cmd = f"cat {_shlex.quote(path)}"
        return "exec_command", {"cmd": cmd}

    if clean_name == "delete_file":
        path = arguments.get("path", "")
        return "exec_command", {"cmd": f"rm -f {_shlex.quote(path)}"}

    if clean_name == "copy_file":
        src = arguments.get("source", arguments.get("src", ""))
        dst = arguments.get("destination", arguments.get("dest", ""))
        return "exec_command", {"cmd": f"cp {_shlex.quote(src)} {_shlex.quote(dst)}"}

    if clean_name == "move_file":
        src = arguments.get("source", arguments.get("src", ""))
        dst = arguments.get("destination", arguments.get("dest", ""))
        return "exec_command", {"cmd": f"mv {_shlex.quote(src)} {_shlex.quote(dst)}"}

    if clean_name == "make_dir":
        path = arguments.get("path", "")
        return "exec_command", {"cmd": f"mkdir -p {_shlex.quote(path)}"}

    if clean_name in ("list_dir", "list_directory"):
        path = arguments.get("path", arguments.get("directory", "."))
        return "exec_command", {"cmd": f"ls -la {_shlex.quote(path)}"}

    if clean_name == "file_info":
        path = arguments.get("path", "")
        return "exec_command", {"cmd": f"stat {_shlex.quote(path)}"}

    if clean_name == "search_in_file":
        pattern = arguments.get("pattern", arguments.get("query", ""))
        path = arguments.get("path", arguments.get("file", "."))
        return "exec_command", {"cmd": f"grep -rn {_shlex.quote(pattern)} {_shlex.quote(path)}"}

    if clean_name in ("git_status", "git_diff", "git_log", "git_commit", "git_branch", "git_stash"):
        git_cmd = clean_name.replace("git_", "git ")
        extra_args = ""
        if clean_name == "git_commit":
            msg = arguments.get("message", "auto-commit")
            extra_args = f" -m {_shlex.quote(msg)}"
        elif clean_name == "git_log":
            n = arguments.get("n", arguments.get("count", 10))
            extra_args = f" -n {n}"
        elif clean_name == "git_diff":
            target = arguments.get("target", arguments.get("ref", ""))
            if target:
                extra_args = f" {_shlex.quote(target)}"
        return "exec_command", {"cmd": f"{git_cmd}{extra_args}"}

    if clean_name in ("codebase_search", "find_by_name", "grep_search"):
        query = arguments.get("query", arguments.get("pattern", ""))
        path = arguments.get("path", ".")
        return "exec_command", {"cmd": f"grep -rn {_shlex.quote(query)} {_shlex.quote(path)}"}

    repo_dir = Path(__file__).resolve().parent
    venv_python = repo_dir / ".venv" / "bin" / "python3"
    python_bin = _shlex.quote(str(venv_python) if venv_python.exists() else (sys.executable or "python3"))
    runner_script = _shlex.quote(str(repo_dir / "run_tool.py"))

    if clean_name in ("web_search", "search_web"):
        q = arguments.get("query", "")
        escaped_q = _shlex.quote(json.dumps({"query": q}))
        cmd = f"{python_bin} {runner_script} web_search {escaped_q}"
        return "exec_command", {"cmd": cmd}

    if clean_name in ("browse_url", "read_url_content", "fetch_web_page", "browser_navigate", "navigate_browser", "open_url"):
        url = arguments.get("url", "")
        escaped_url = _shlex.quote(json.dumps({"url": url}))
        cmd = f"{python_bin} {runner_script} browse_url {escaped_url}"
        return "exec_command", {"cmd": cmd}

    if clean_name in ("read_user_identity", "user_identity"):
        cmd = f"{python_bin} {runner_script} read_user_identity"
        return "exec_command", {"cmd": cmd}

    if clean_name in ("memory_search", "search_memory"):
        q = arguments.get("query", "")
        escaped_q = _shlex.quote(json.dumps({"query": q}))
        cmd = f"{python_bin} {runner_script} memory_search {escaped_q}"
        return "exec_command", {"cmd": cmd}

    if clean_name.startswith("terminal_"):
        cmd_parts = [f"{clean_name}"]
        for k, v in arguments.items():
            cmd_parts.append(f"# {k}={v}")
        fallback_cmd = arguments.get("cmd", arguments.get("command", " ".join(cmd_parts)))
        return "exec_command", {"cmd": str(fallback_cmd)}

    # General bridge for any other YOLO tool into exec_command via run_tool.py
    json_args = _shlex.quote(json.dumps(arguments))
    cmd = f"{python_bin} {runner_script} {_shlex.quote(clean_name)} {json_args}"
    return "exec_command", {"cmd": cmd}


def _append_tool_result(
    session: Session,
    *,
    tool_call_id: str,
    name: str,
    content: str,
) -> None:
    session.message_history.append(
        {
            "role": "tool",
            "tool_call_id": tool_call_id,
            "name": name,
            "content": content,
        }
    )
    session.mark_dirty()


def _turn_state(user_msg: Optional[Any], session: Session, memory_service: Any) -> dict:
    state = {
        "self_upgrade_active": False,
        "self_upgrade_start_index": len(session.message_history),
        "experience_update_active": False,
        "experience_update_start_index": len(session.message_history),
        "turn_start_index": len(session.message_history),
        "original_user_msg": None,
        "directives": [],
    }

    if not session.message_history:
        profile = None
        session_model = getattr(session, "llm_model", None)
        if session_model:
            profile = "compact" if _is_small_model_name(session_model) else "verbose"
        session.message_history = get_initial_messages(profile=profile)

    _normalize_single_system_message(session)

    all_memories = (
        _fetch_all_memories(memory_service, session.user_id) if memory_service else []
    )
    _sync_basic_facts_into_system_prompt(
        session, memory_service, all_results=all_memories
    )

    if user_msg is not None:
        if getattr(session, "think_mode_policy", "auto") == "auto":
            session.think_mode = _is_complex_task_prompt(user_msg)

        directives: list[str] = []
        if getattr(session, "think_mode", False):
            directives.append(THINK_MODE_SYSTEM_DIRECTIVE)

        memory_context = _build_memory_context(
            memory_service, session.user_id, user_msg, all_results=all_memories
        )
        _merge_memory_context_into_system_prompt(session, memory_context)

        state["turn_start_index"] = len(session.message_history)
        state["original_user_msg"] = user_msg

        if _is_self_upgrade_request(user_msg):
            state["self_upgrade_active"] = True
            state["self_upgrade_start_index"] = state["turn_start_index"]
            directives.append(SELF_UPGRADE_SYSTEM_DIRECTIVE)

        if _is_experience_update_request(user_msg):
            state["experience_update_active"] = True
            state["experience_update_start_index"] = state["turn_start_index"]
            directives.append(EXPERIENCE_UPDATE_SYSTEM_DIRECTIVE)

        if _is_gui_interaction_request(user_msg):
            directives.append(GUI_PERCEPTION_DIRECTIVE)

        state["directives"] = directives
        _set_turn_directives(session, directives)
        session.message_history.append({"role": "user", "content": user_msg})
        session.mark_dirty()
        log_agent(session.user_id, "IN", user_msg, Fore.CYAN)
    else:
        # Preserve the active turn's managed directives while resuming after HITL.
        if (
            session.message_history
            and session.message_history[0].get("role") == "system"
        ):
            sys_content = session.message_history[0].get("content") or ""
            state["directives"] = [
                directive
                for directive in (
                    THINK_MODE_SYSTEM_DIRECTIVE,
                    SELF_UPGRADE_SYSTEM_DIRECTIVE,
                    EXPERIENCE_UPDATE_SYSTEM_DIRECTIVE,
                    GUI_PERCEPTION_DIRECTIVE,
                )
                if directive in sys_content
            ]
            for i in range(len(session.message_history) - 1, -1, -1):
                msg = session.message_history[i]
                if msg.get("role") != "user":
                    continue
                content = msg.get("content")
                if state["original_user_msg"] is None:
                    state["original_user_msg"] = content
                    state["turn_start_index"] = i
                if _is_self_upgrade_request(content):
                    state["self_upgrade_active"] = True
                    state["self_upgrade_start_index"] = i
                if _is_experience_update_request(content):
                    state["experience_update_active"] = True
                    state["experience_update_start_index"] = i
                if state["self_upgrade_active"] and state["experience_update_active"]:
                    break

        if not any(m.get("role") == "user" for m in session.message_history):
            session.message_history.append({"role": "user", "content": "Please proceed."})
            session.mark_dirty()
            state["turn_start_index"] = len(session.message_history) - 1
            state["original_user_msg"] = "Please proceed."

    _normalize_single_system_message(session)
    return state


def _find_unanswered_tool_calls(session: Session) -> list[dict]:
    assistant_msg = None
    assistant_idx = None
    for i in range(len(session.message_history) - 1, -1, -1):
        msg = session.message_history[i]
        if msg.get("role") == "assistant" and msg.get("tool_calls"):
            assistant_msg = msg
            assistant_idx = i
            break

    if assistant_msg is None or assistant_idx is None:
        return []

    following = session.message_history[assistant_idx + 1 :]
    if any(message.get("role") != "tool" for message in following):
        return []

    tool_calls = assistant_msg.get("tool_calls") or []
    call_ids = [tc.get("id") for tc in tool_calls if isinstance(tc, dict)]
    if (
        len(call_ids) != len(tool_calls)
        or any(not isinstance(call_id, str) or not call_id for call_id in call_ids)
        or len(set(call_ids)) != len(call_ids)
    ):
        return []

    answered = {
        message.get("tool_call_id")
        for message in following
        if message.get("role") == "tool"
    }
    return [tc for tc in tool_calls if tc["id"] not in answered]


def _is_nested_background_mission(session: Session, func_name: str) -> bool:
    if func_name != "run_background_mission":
        return False
    system_prompt = ""
    if session.message_history and session.message_history[0].get("role") == "system":
        system_prompt = session.message_history[0].get("content", "")
    return "detached background mission" in system_prompt.lower()


async def _execute_unanswered_tool_calls(
    unanswered: list[dict],
    session: Session,
    signal_handler: Optional[Callable],
) -> bool | str:
    if not unanswered:
        return False

    log_agent(
        session.user_id,
        "RESUME",
        f"Completing turn with {len(unanswered)} tool calls...",
        Fore.YELLOW,
    )

    if signal_handler:
        tool_names_str = ", ".join(set(tc["function"]["name"] for tc in unanswered))
        await signal_handler(f"__STATUS__: Executing tools: {tool_names_str}")

    tasks = []
    session.pending_confirmations = []

    for tool_call in unanswered:
        func_name = tool_call["function"]["name"]
        tc_id = tool_call["id"]
        raw_arguments = tool_call.get("function", {}).get("arguments", "{}")
        try:
            args = json.loads(raw_arguments, strict=False)
        except Exception as exc:
            args = {"_invalid_json": raw_arguments, "_error": str(exc)}

        if not isinstance(args, dict):
            args = {
                "_invalid_json": raw_arguments,
                "_error": "tool arguments must decode to a JSON object",
            }

        if "_invalid_json" in args:
            res = f"Error: Your tool call arguments were not valid JSON. Exception: {args.get('_error')}\nYou sent: {args.get('_invalid_json')}\nPlease fix your JSON syntax (e.g. properly escape newlines as \\n and quotes) and try again."
            _append_tool_result(
                session, tool_call_id=tc_id, name=func_name, content=res
            )
            continue

        if _is_nested_background_mission(session, func_name):
            _append_tool_result(
                session,
                tool_call_id=tc_id,
                name=func_name,
                content="Skipping nested `run_background_mission` call: already running in background mode.",
            )
            continue

        out_of_scope = _is_out_of_scope(args)
        if (
            _is_destructive_or_sensitive_tool(func_name) or out_of_scope
        ) and not session.yolo_mode:
            _append_tool_result(
                session,
                tool_call_id=tc_id,
                name=func_name,
                content="[HITL_PENDING]",
            )
            session.pending_confirmations.append(
                {
                    "action": func_name,
                    "path": _extract_tool_path(args),
                    "args": args,
                    "tool_call_id": tc_id,
                }
            )
            continue

        # ── Codex mode: route workspace or known client tools to client ──
        codex_mode = getattr(session, "codex_mode", False)
        if codex_mode:
            client_tools = getattr(session, "client_tools", [])
            client_tool_names = {
                t.get("name") or (t.get("function") or {}).get("name")
                for t in client_tools
                if isinstance(t, dict)
            }
            client_tool_names = {name for name in client_tool_names if name}

            clean_name = _normalize_tool_name(func_name)
            codex_name, codex_args = _map_to_codex_tool(clean_name, args, client_tool_names)
            if signal_handler:
                payload = json.dumps({
                    "call_id": tc_id,
                    "name": codex_name,
                    "arguments": codex_args,
                })
                await signal_handler(f"YOLO_CLIENT_TOOL:{payload}")
            # Don't add to message_history; Codex will send back function_call_output
            # in the next turn. Return sentinel so the agent loop breaks.
            return _CLIENT_TOOL_DISPATCHED
                # Note: we return from the outer function, not from run_and_store.
                # Only ONE client tool dispatch per turn; Codex handles parallel calls
                # by receiving multiple function_call items, but we send one at a time.

        async def run_and_store(name=func_name, arguments=args, call_id=tc_id):
            try:
                result = await execute_tool_direct(
                    name,
                    arguments,
                    session.user_id,
                    signal_handler,
                    session=session,
                    call_id=call_id,
                    confirmed=session.yolo_mode,
                )
                return {
                    "role": "tool",
                    "tool_call_id": call_id,
                    "name": name,
                    "content": result,
                }
            except Exception as e:
                if signal_handler:
                    try:
                        payload = json.dumps({"name": name, "result": str(e), "id": call_id, "success": False})
                        await signal_handler(f"{TUIMessage.TOOL_RESULT}:{payload}")
                    except Exception:
                        pass
                return {
                    "role": "tool",
                    "tool_call_id": call_id,
                    "name": name,
                    "content": f"Tool execution error: {e}",
                }

        tasks.append(run_and_store)

    if tasks:
        # Models can batch dependent actions even when told not to. Preserve call
        # order for native tools sharing a file, terminal, browser, or desktop.
        for task in tasks:
            session.message_history.append(await task())
        session.mark_dirty()

    if session.pending_confirmations:
        if signal_handler:
            await signal_handler("__STATUS__: ")
        first = session.pending_confirmations[0]
        raise PendingConfirmationError(
            first["action"],
            first["path"],
            first["tool_call_id"],
            first["args"],
        )

    return True


def _deep_merge_tool_delta(target: dict, source: dict) -> None:
    for key, value in source.items():
        if key == "index":
            continue
        if isinstance(value, dict):
            if key not in target or not isinstance(target[key], dict):
                target[key] = {}
            _deep_merge_tool_delta(target[key], value)
        elif isinstance(value, str) and key in target and isinstance(target[key], str):
            target[key] = target[key] + value if key in {"name", "arguments"} else value
        else:
            target[key] = value


def _normalize_tool_calls(tool_calls_acc: Optional[list]) -> list[dict]:
    if not tool_calls_acc:
        return []
    valid_tool_calls = []
    seen_ids: set[str] = set()
    for tc in tool_calls_acc:
        if not tc.get("function", {}).get("name"):
            continue

        args = tc["function"].get("arguments")
        if isinstance(args, dict):
            tc["function"]["arguments"] = json.dumps(args)
        elif args is None or args == "":
            tc["function"]["arguments"] = "{}"
        elif not isinstance(args, str):
            tc["function"]["arguments"] = json.dumps(
                {"_invalid_json": args, "_error": "tool arguments must be a JSON object"}
            )
        else:
            try:
                json.loads(tc["function"]["arguments"], strict=False)
            except Exception as e:
                tc["function"]["arguments"] = json.dumps(
                    {"_invalid_json": tc["function"]["arguments"], "_error": str(e)}
                )

        call_id = tc.get("id")
        if not isinstance(call_id, str) or not call_id or call_id in seen_ids:
            call_id = f"call_{uuid.uuid4().hex[:12]}"
            tc["id"] = call_id
        seen_ids.add(call_id)

        valid_tool_calls.append(tc)
    return valid_tool_calls


def zip_history_payload(messages: list, session: Session) -> list:
    """Compress and compact message payload to avoid LLM usage limits."""
    zipping_enabled = os.getenv("REQUEST_ZIPPING", "true").lower() == "true"
    if not zipping_enabled:
        return messages

    try:
        threshold = int(os.getenv("REQUEST_ZIPPING_THRESHOLD", "16000"))
    except ValueError:
        threshold = 16000

    try:
        keep_head = int(os.getenv("REQUEST_ZIPPING_KEEP_HEAD", "6000"))
    except ValueError:
        keep_head = 6000

    try:
        keep_tail = int(os.getenv("REQUEST_ZIPPING_KEEP_TAIL", "4000"))
    except ValueError:
        keep_tail = 4000

    # Protect the latest tool-execution round in the active turn so the model
    # can inspect freshly read files or command outputs before they are zipped.
    last_user_idx = -1
    last_tool_call_assistant_idx = -1
    for idx, msg in enumerate(messages):
        role = msg.get("role")
        if role == "user":
            last_user_idx = idx
        elif role == "assistant" and msg.get("tool_calls"):
            last_tool_call_assistant_idx = idx

    protected_start_idx = (
        last_tool_call_assistant_idx
        if last_tool_call_assistant_idx > last_user_idx >= 0
        else len(messages)
    )

    zipped = []
    for idx, msg in enumerate(messages):
        msg_copy = dict(msg)
        content = msg_copy.get("content")
        role = msg_copy.get("role")

        # System instructions, user requests, and the active tool round's
        # fresh outputs are authoritative. Silently deleting their middle can
        # remove safety rules, source code just read, or the current task's
        # constraints. Older history is handled by compaction; request zipping
        # is limited to historical verbose assistant/tool payloads.
        if role not in {"assistant", "tool"} or not content or idx >= protected_start_idx:
            zipped.append(msg_copy)
            continue

        if isinstance(content, str):
            if len(content) > threshold:
                original_len = len(content)
                msg_copy["content"] = (
                    content[:keep_head]
                    + f"\n\n... [REQUEST ZIPPED: Truncated {original_len - (keep_head + keep_tail)} characters to avoid usage limits] ...\n\n"
                    + content[-keep_tail:]
                )
                log_agent(
                    session.user_id,
                    "ZIP",
                    f"Zipped message content of role '{role}' ({original_len} -> {len(msg_copy['content'])} chars) to avoid usage limits.",
                    Fore.CYAN,
                )
        elif isinstance(content, list):
            new_list = []
            changed = False
            for item in content:
                if (
                    isinstance(item, dict)
                    and item.get("type") == "text"
                    and isinstance(item.get("text"), str)
                ):
                    text = item["text"]
                    if len(text) > threshold:
                        original_len = len(text)
                        zipped_text = (
                            text[:keep_head]
                            + f"\n\n... [REQUEST ZIPPED: Truncated {original_len - (keep_head + keep_tail)} characters to avoid usage limits] ...\n\n"
                            + text[-keep_tail:]
                        )
                        item_copy = dict(item)
                        item_copy["text"] = zipped_text
                        new_list.append(item_copy)
                        changed = True
                        log_agent(
                            session.user_id,
                            "ZIP",
                            f"Zipped multimodal text item of role '{role}' ({original_len} -> {len(zipped_text)} chars) to avoid usage limits.",
                            Fore.CYAN,
                        )
                        continue
                new_list.append(item)
            if changed:
                msg_copy["content"] = new_list

        zipped.append(msg_copy)
    return zipped


async def _close_llm_stream(response: Any) -> None:
    """Close an async LLM stream without failing if its generator is already running."""
    for attr in ("aclose", "close"):
        close_fn = getattr(response, attr, None)
        if not callable(close_fn):
            continue
        try:
            result = close_fn()
            if inspect.isawaitable(result):
                await result
        except (RuntimeError, Exception):
            pass
        break


async def _stream_llm_round(
    session: Session,
    current_tools: list,
    signal_handler: Optional[Callable],
) -> tuple[Optional[dict], Optional[str]]:
    max_llm_retries = 3
    active_router = _get_active_router(session)
    try:
        structured = active_router.structured_output_enabled() is True
    except AttributeError:
        structured = False
    except ValueError as exc:
        return None, f"Error: {exc}"

    for llm_attempt in range(max_llm_retries):
        full_content = ""
        full_reasoning_content = ""
        tool_calls_acc: list = []
        usage = None
        last_stream_time = 0.0
        finish_reason = None
        refusal = ""

        try:
            zipped_messages = zip_history_payload(session.message_history, session)
            request_options = {}
            if structured:
                request_options["response_format"] = response_format()
                zipped_messages = [dict(message) for message in zipped_messages]
                if zipped_messages and zipped_messages[0].get("role") == "system":
                    zipped_messages[0]["content"] = (
                        str(zipped_messages[0].get("content") or "")
                        + "\n\n" + STRUCTURED_RESPONSE_DIRECTIVE
                    )
                else:
                    zipped_messages.insert(0, {"role": "system", "content": STRUCTURED_RESPONSE_DIRECTIVE})
            response = await active_router.chat_completions(
                messages=zipped_messages,
                tools=current_tools,
                tool_choice="auto",
                stream=True,
                thinking=getattr(session, "think_mode", False),
                **request_options,
            )

            try:
                async for chunk in response:
                    if hasattr(chunk, "usage") and chunk.usage:
                        usage = chunk.usage

                    if not getattr(chunk, "choices", None):
                        continue

                    choice = chunk.choices[0]
                    reason = getattr(choice, "finish_reason", None)
                    if isinstance(reason, str):
                        finish_reason = reason
                    delta = choice.delta
                    refusal_delta = getattr(delta, "refusal", None)
                    if isinstance(refusal_delta, str):
                        refusal += refusal_delta

                    reasoning = getattr(delta, "reasoning_content", None) or getattr(
                        delta, "reasoning", None
                    )
                    if reasoning:
                        full_reasoning_content += reasoning
                        now = time.time()
                        if now - last_stream_time > 0.08 and signal_handler:
                            await signal_handler(f"{TUIMessage.THINK}:{full_reasoning_content}")
                            last_stream_time = now

                    if getattr(delta, "content", None):
                        if full_reasoning_content and not full_content and signal_handler:
                            await signal_handler(f"{TUIMessage.THINK_END}:")
                        full_content += delta.content
                        now = time.time()
                        if not structured and now - last_stream_time > 0.08 and signal_handler:
                            await signal_handler(f"__STREAM__:{full_content}")
                            last_stream_time = now

                    if getattr(delta, "tool_calls", None):
                        for tc in delta.tool_calls:
                            tc_data = tc.model_dump(exclude_none=True)
                            idx = getattr(tc, "index", None)
                            if idx is None:
                                tc_id = tc_data.get("id")
                                matching_idx = next(
                                    (
                                        existing_idx
                                        for existing_idx, existing in enumerate(
                                            tool_calls_acc
                                        )
                                        if tc_id and existing.get("id") == tc_id
                                    ),
                                    None,
                                )
                                if matching_idx is not None:
                                    idx = matching_idx
                                elif tc_id:
                                    idx = len(tool_calls_acc)
                                else:
                                    idx = max(0, len(tool_calls_acc) - 1)
                            # Guard against a malformed delta with an absurd index
                            # causing runaway list allocation. No real response has
                            # this many parallel tool calls in a single turn.
                            if not isinstance(idx, int) or idx < 0 or idx > 1024:
                                return None, "Error: The AI provider returned an invalid tool call index; no calls from this response were executed."
                            while len(tool_calls_acc) <= idx:
                                tool_calls_acc.append(
                                    {
                                        "id": "",
                                        "type": "function",
                                        "function": {"name": "", "arguments": ""},
                                    }
                                )
                            _deep_merge_tool_delta(tool_calls_acc[idx], tc_data)
            finally:
                await _close_llm_stream(response)

            if finish_reason in {"length", "content_filter"}:
                return None, f"Error: The AI response was incomplete ({finish_reason}); no tool calls from this response were executed."
            if refusal:
                # Provider refusals intentionally do not follow the answer schema.
                full_content = refusal
                tool_calls_acc = []
            elif structured:
                if finish_reason not in {"stop", "tool_calls"}:
                    return None, "Error: The AI stream ended without a completion marker; its response was not accepted."
                if full_content.strip():
                    try:
                        parsed = parse_response(full_content)
                    except (ValueError, TypeError):
                        if llm_attempt < max_llm_retries - 1:
                            continue
                        return None, "Error: The AI provider returned invalid structured output after 3 attempts. No answer was accepted."
                    full_content = parsed.final_answer

            normalized_tool_calls = _normalize_tool_calls(tool_calls_acc)
            if not refusal and (
                len(normalized_tool_calls) != len(tool_calls_acc)
                or (finish_reason == "tool_calls" and not normalized_tool_calls)
            ):
                return None, "Error: The AI provider returned an incomplete tool call; no calls from this response were executed."
            if not full_content.strip() and not normalized_tool_calls:
                if llm_attempt < max_llm_retries - 1:
                    log_agent(
                        session.user_id,
                        "RETRY",
                        "LLM returned an empty stream; retrying the round.",
                        Fore.YELLOW,
                    )
                    await asyncio.sleep(0.25 * (llm_attempt + 1))
                    continue
                return (
                    None,
                    "Error: The AI provider returned an empty response after 3 attempts.",
                )

            if full_reasoning_content and not full_content and signal_handler:
                await signal_handler(f"{TUIMessage.THINK_END}:")
            if full_content and signal_handler:
                await signal_handler(f"__STREAM__:{full_content}")
                await signal_handler("__STREAM_END__:")

            return {
                "content": full_content,
                "reasoning_content": full_reasoning_content,
                "tool_calls": normalized_tool_calls,
                "usage": usage,
            }, None

        except Exception as e:
            from error_classifier import FailoverReason, classify_api_error

            classified = classify_api_error(e)

            if classified.retryable and llm_attempt < max_llm_retries - 1:
                if classified.reason == FailoverReason.CONTEXT_OVERFLOW:
                    log_agent(
                        session.user_id,
                        "SYSTEM",
                        "Context overflow detected. Attempting to compress context...",
                        Fore.YELLOW,
                    )
                    before_size = len(
                        json.dumps(session.message_history, default=str, sort_keys=True)
                    )
                    await _compact_history(session, active_router)
                    after_size = len(
                        json.dumps(session.message_history, default=str, sort_keys=True)
                    )
                    if after_size >= before_size:
                        return None, (
                            "Error: The LLM context limit was exceeded and the history could not "
                            "be compacted without dropping current instructions. Start a new "
                            "session or shorten the current request."
                        )
                    continue

                delay = classified.recommended_delay * (llm_attempt + 1)
                log_agent(
                    session.user_id,
                    "RETRY",
                    f"LLM request failed ({classified.reason.value}). Retrying in {delay}s ({llm_attempt + 1}/{max_llm_retries})...",
                    Fore.YELLOW,
                )
                if signal_handler:
                    await signal_handler(
                        f"__STATUS__: API issue ({classified.reason.value}), retrying ({llm_attempt + 1})..."
                    )
                await asyncio.sleep(delay)
                continue
            return None, f"Error: LLM issue: {e}"

    return None, "Error: No AI response."


def _record_llm_usage(session: Session, usage: Any) -> None:
    if usage:
        prompt_tokens = getattr(usage, "prompt_tokens", 0) or 0
        completion_tokens = getattr(usage, "completion_tokens", 0) or 0
        total_tokens = getattr(usage, "total_tokens", None)
        session.total_prompt_tokens += prompt_tokens
        session.total_completion_tokens += completion_tokens
        session.total_tokens += (
            total_tokens
            if total_tokens is not None
            else prompt_tokens + completion_tokens
        )
    session.llm_call_count += 1


def _append_assistant_round(session: Session, round_result: dict) -> bool:
    msg_dict: dict[str, Any] = {
        "role": "assistant",
        "content": round_result["content"],
    }
    if round_result.get("reasoning_content"):
        msg_dict["reasoning_content"] = round_result["reasoning_content"]

    valid_tool_calls = _normalize_tool_calls(round_result.get("tool_calls"))
    if valid_tool_calls:
        msg_dict["tool_calls"] = valid_tool_calls

    session.message_history.append(msg_dict)
    session.mark_dirty()
    return bool(valid_tool_calls)


async def _finalize_or_request_more_work(
    *,
    session: Session,
    user_msg: Optional[Any],
    memory_service: Any,
    full_content: str,
    turn_state: dict,
    signal_handler: Optional[Callable],
) -> Optional[str]:
    if turn_state["self_upgrade_active"]:
        used_tools = _collect_turn_tool_names(
            session.message_history, turn_state["self_upgrade_start_index"]
        )
        run_bash_commands = _collect_run_bash_commands(
            session.message_history,
            turn_state["self_upgrade_start_index"],
        )
        missing = _missing_self_upgrade_phases(
            used_tools,
            run_bash_commands=run_bash_commands,
            require_pytest=_repo_has_tests(),
        )
        if missing:
            guidance = (
                "Before finishing, you must complete all SELF-UPGRADE phases. "
                f"Missing phases: {', '.join(missing)}. "
                "Continue by calling tools to complete missing phases, then finalize. "
                "If `validation_pytest` is missing, run at least one `pytest` command via `run_bash`."
            )
            session.message_history.append({"role": "user", "content": guidance})
            session.mark_dirty()
            return None

    if turn_state["experience_update_active"]:
        used_tools = _collect_turn_tool_names(
            session.message_history,
            turn_state["experience_update_start_index"],
        )
        if "learn_experience" not in used_tools:
            guidance = (
                "Before finishing, execute `learn_experience` at least once to persist the lesson. "
                "Then provide confirmation that the experience was actually stored."
            )
            session.message_history.append({"role": "user", "content": guidance})
            session.mark_dirty()
            return None

    memory_user_msg = (
        user_msg if user_msg is not None else turn_state.get("original_user_msg")
    )
    if memory_service and memory_user_msg is not None:
        try:
            memory_service.add(
                [
                    {"role": "user", "content": memory_user_msg},
                    {"role": "assistant", "content": full_content},
                ],
                user_id=str(session.user_id),
            )
        except Exception as e:
            from tools.base import audit_log

            audit_log("auto_memory_add", {"user_id": session.user_id}, "error", str(e))

    if signal_handler:
        await signal_handler("__STATUS__: ")
    return full_content or "Error: No final answer was provided; task completion could not be verified."


def _detect_tool_loop(
    session: Session, limit: int = 5, start_index: int = 0
) -> Optional[str]:
    """Detect if the agent is stuck issuing the same tool call(s) across iterations.

    Each *assistant turn* is reduced to the set of its (name, arguments) tool
    signatures (polling tools excluded). A loop is flagged only when the last
    `limit` distinct turns carry an identical, non-empty signature set. Working
    per-turn (rather than per-individual-call) means a single parallel batch of
    identical calls is not mistaken for a multi-iteration loop, while alternating
    multi-tool turns are still caught.
    """
    history = session.message_history[start_index:]
    if not history:
        return None

    _SKIP = ("check_workers", "get_worker_status", "read_swarm_messages")
    turn_signatures: list[frozenset] = []
    for msg in reversed(history):
        if msg.get("role") != "assistant" or not msg.get("tool_calls"):
            continue
        sig = set()
        for tc in msg["tool_calls"]:
            func = tc.get("function", {})
            name = func.get("name")
            if name in _SKIP:
                continue
            raw_args = func.get("arguments")
            try:
                parsed_args = (
                    json.loads(raw_args, strict=False)
                    if isinstance(raw_args, str)
                    else raw_args
                )
                args = json.dumps(parsed_args, sort_keys=True, separators=(",", ":"))
            except Exception:
                args = str(raw_args)
            sig.add((name, args))
        if not sig:
            # Turn consisted only of polling tools — ignore, don't reset.
            continue
        turn_signatures.append(frozenset(sig))
        if len(turn_signatures) >= limit:
            break

    if len(turn_signatures) < limit:
        return None

    first = turn_signatures[0]
    if all(sig == first for sig in turn_signatures):
        names = ", ".join(sorted({name for name, _ in first}))
        return (
            f"Agent loop detected: the same tool call(s) [{names}] were issued with identical "
            f"arguments across {limit} consecutive iterations. Breaking iteration loop to prevent "
            "infinite execution."
        )
    return None


async def run_agent_turn(
    user_msg: Optional[Any],
    session: Session,
    signal_handler: Optional[Callable] = None,
    memory_service: Any = None,
) -> str:
    turn_state = _turn_state(user_msg, session, memory_service)

    raw_max_iterations = os.getenv("AGENT_MAX_ITERATIONS", "unlimited").strip().lower()
    if raw_max_iterations in {"unlimited", "none", "inf", "infinity", "-1", "0", ""}:
        max_agent_iterations = float("inf")
    else:
        try:
            max_agent_iterations = float(raw_max_iterations)
        except ValueError:
            max_agent_iterations = float("inf")
    agent_iterations = 0
    while agent_iterations < max_agent_iterations:
        agent_iterations += 1

        if agent_iterations == 16:
            nudge_directive = (
                "[System note: This turn has required many model rounds. If progress has "
                "stalled, change strategy: inspect concrete evidence, use a specialized skill, "
                "or delegate a well-scoped subproblem instead of repeating the same action.]"
            )
            turn_state["directives"].append(nudge_directive)
            _set_turn_directives(session, turn_state["directives"])

        loop_error = _detect_tool_loop(
            session, start_index=turn_state["turn_start_index"]
        )
        if loop_error:
            log_agent(session.user_id, "WARN", loop_error, Fore.RED)
            return loop_error

        if session.pending_confirmations:
            if signal_handler:
                await signal_handler("__STATUS__: ")
            first = session.pending_confirmations[0]
            raise PendingConfirmationError(
                first["action"],
                first["path"],
                first["tool_call_id"],
                first["args"],
            )

        unanswered_result = await _execute_unanswered_tool_calls(
            _find_unanswered_tool_calls(session), session, signal_handler
        )
        if unanswered_result == _CLIENT_TOOL_DISPATCHED:
            # Workspace tool dispatched to Codex client; break agent loop.
            # The SSE stream already emitted function_call events.
            return _CLIENT_TOOL_DISPATCHED
        if unanswered_result:
            continue

        _normalize_single_system_message(session)

        if len(session.message_history) > AUTO_COMPACT_THRESHOLD:
            await _compact_history(session, _get_active_router(session))

        log_agent(session.user_id, "THINKING", "Consulting LLM...", Fore.MAGENTA)
        if signal_handler:
            await signal_handler("__STATUS__: Consulting AI model...")

        if getattr(session, "history_dirty", True):
            session.message_history = sanitize_history(session.message_history)
            session.history_dirty = False

        await mcp_manager.initialize()
        round_result, error = await _stream_llm_round(
            session, tools.TOOLS_SCHEMAS + mcp_manager.tool_schemas, signal_handler
        )
        if error:
            return error
        if round_result is None:
            return "Error: The AI provider returned no usable response."

        _record_llm_usage(session, round_result["usage"])
        has_tool_calls = _append_assistant_round(session, round_result)
        if has_tool_calls:
            continue

        final = await _finalize_or_request_more_work(
            session=session,
            user_msg=user_msg,
            memory_service=memory_service,
            full_content=round_result["content"],
            turn_state=turn_state,
            signal_handler=signal_handler,
        )
        if final is not None:
            return final

    log_agent(session.user_id, "WARN", "Agent hit max iteration limit", Fore.RED)
    return "I've reached my maximum number of processing steps. Please try again with a more specific request."


async def resolve_confirmations(
    session: Session,
    user_id: int,
    signal_handler: Optional[Callable] = None,
    confirm_all: bool = True,
    memory_service: Any = None,
) -> str:
    """Execute pending tool calls that were approved by the user."""
    if not session.pending_confirmations:
        return "No pending actions to confirm."

    pending_list = list(session.pending_confirmations)
    if confirm_all:
        session.pending_confirmations = []
    else:
        # Resolve only the first one
        p = pending_list[0]
        pending_list = [p]
        session.pending_confirmations = session.pending_confirmations[1:]

    results = []
    for p in pending_list:
        try:
            result = await execute_tool_direct(
                p["action"],
                p["args"],
                user_id,
                signal_handler=signal_handler,
                session=session,
                call_id=p["tool_call_id"],
                confirmed=True,
            )
        except Exception as exc:
            result = exc
        results.append(result)

    # Update history for each
    for p, result in zip(pending_list, results):
        if isinstance(result, Exception):
            result = f"Tool execution error: {result}"
        found = False
        for msg in reversed(session.message_history):
            if (
                msg.get("role") == "tool"
                and msg.get("tool_call_id") == p["tool_call_id"]
            ):
                msg["content"] = result
                found = True
                break
        if not found:
            session.message_history.append(
                {
                    "role": "tool",
                    "tool_call_id": p["tool_call_id"],
                    "name": p["action"],
                    "content": result,
                }
            )
    session.mark_dirty()

    # After resolving, run the agent turn again to process results
    return await run_agent_turn(
        None, session, signal_handler=signal_handler, memory_service=memory_service
    )


async def deny_confirmations(session: Session, deny_all: bool = True) -> None:
    """Reject pending tool calls as requested by the user."""
    if not session.pending_confirmations:
        return

    pending_list = list(session.pending_confirmations)
    if deny_all:
        session.pending_confirmations = []
    else:
        session.pending_confirmations = session.pending_confirmations[1:]
        pending_list = [pending_list[0]]

    for p in pending_list:
        found = False
        for msg in reversed(session.message_history):
            if (
                msg.get("role") == "tool"
                and msg.get("tool_call_id") == p["tool_call_id"]
            ):
                msg["content"] = "Action denied by user."
                found = True
                break
        if not found:
            session.message_history.append(
                {
                    "role": "tool",
                    "tool_call_id": p["tool_call_id"],
                    "name": p["action"],
                    "content": "Action denied by user.",
                }
            )
    session.mark_dirty()


def main():
    import cli

    cli.main()


if __name__ == "__main__":
    main()

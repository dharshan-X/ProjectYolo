import ast
import asyncio
import contextlib
import inspect
import io
import json
import math
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict

from tools.base import audit_log
from tools.registry import TOOL_REGISTRY, register_tool

_REPL_NAMESPACE: Dict[str, Any] = {}


def _build_tool_wrappers() -> Dict[str, Any]:
    """Expose registered Ciel tools inside the Python REPL namespace."""
    wrappers: Dict[str, Any] = {}
    for name, fn in TOOL_REGISTRY.items():
        if name == "repl":
            continue
        wrappers[name] = fn
    return wrappers


def _ensure_repl_namespace(reset: bool = False) -> Dict[str, Any]:
    global _REPL_NAMESPACE
    if reset or not _REPL_NAMESPACE:
        _REPL_NAMESPACE = {
            "__name__": "__ciel_repl__",
            "asyncio": asyncio,
            "json": json,
            "math": math,
            "os": os,
            "Path": Path,
            "re": re,
        }
    _REPL_NAMESPACE.update(_build_tool_wrappers())
    return _REPL_NAMESPACE


async def _exec_python_repl(code: str, reset: bool, timeout: int) -> str:
    ns = _ensure_repl_namespace(reset=reset)
    stdout_buf = io.StringIO()
    stderr_buf = io.StringIO()

    async def _run_code() -> Any:
        tree = ast.parse(code, filename="<repl>", mode="exec")
        last_expr = None
        if tree.body and isinstance(tree.body[-1], ast.Expr):
            last_expr = ast.Expression(tree.body.pop().value)
            ast.fix_missing_locations(tree)
            ast.fix_missing_locations(last_expr)

        if tree.body:
            compiled_exec = compile(
                tree,
                filename="<repl>",
                mode="exec",
                flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT,
            )
            exec_res = eval(compiled_exec, ns, ns)
            if inspect.iscoroutine(exec_res):
                await exec_res

        if last_expr is not None:
            compiled_eval = compile(
                last_expr,
                filename="<repl>",
                mode="eval",
                flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT,
            )
            val = eval(compiled_eval, ns, ns)
            if inspect.iscoroutine(val):
                val = await val
            return val
        return None

    try:
        with contextlib.redirect_stdout(stdout_buf), contextlib.redirect_stderr(stderr_buf):
            result_val = await asyncio.wait_for(_run_code(), timeout=timeout)
    except asyncio.TimeoutError:
        return f"Error: REPL execution timed out after {timeout} seconds."
    except Exception as exc:
        out = stdout_buf.getvalue()
        err = stderr_buf.getvalue()
        prefix = f"{out}\n{err}".strip()
        err_msg = f"Error in REPL ({type(exc).__name__}): {exc}"
        return f"{prefix}\n{err_msg}".strip() if prefix else err_msg

    parts = []
    out_text = stdout_buf.getvalue().rstrip()
    err_text = stderr_buf.getvalue().rstrip()
    if out_text:
        parts.append(out_text)
    if err_text:
        parts.append(f"[STDERR]\n{err_text}")
    if result_val is not None:
        parts.append(repr(result_val))

    return "\n".join(parts) if parts else "(REPL executed successfully, no output)"


@register_tool()
async def repl(
    code: str,
    language: str = "python",
    reset: bool = False,
    timeout: int = 30,
) -> str:
    """Execute Python or JavaScript code in an interactive REPL with persistent state and tool access."""
    if not isinstance(code, str) or not code.strip():
        err = "Error: `code` must be a non-empty string."
        audit_log("repl", {"language": language}, "error", err)
        return err

    lang = (language or "python").strip().lower()
    if lang not in {"python", "javascript"}:
        err = f"Error: `language` must be 'python' or 'javascript', got '{language}'."
        audit_log("repl", {"language": language}, "error", err)
        return err

    if not isinstance(timeout, int) or timeout < 1:
        timeout = 30
    timeout = min(timeout, 300)

    if lang == "javascript":
        node_bin = shutil.which("node") or shutil.which("nodejs")
        if not node_bin:
            err = "Error: Node.js ('node') is not installed on this system."
            audit_log("repl", {"language": lang}, "error", err)
            return err
        try:
            proc = await asyncio.to_thread(
                subprocess.run,
                [node_bin, "-e", code],
                capture_output=True,
                text=True,
                timeout=timeout,
            )
            out = (proc.stdout or "").rstrip()
            if proc.stderr:
                out = f"{out}\n[STDERR]\n{proc.stderr.rstrip()}".strip()
            if proc.returncode != 0:
                err = f"Error: JavaScript REPL exited with code {proc.returncode}.\n{out}".rstrip()
                audit_log("repl", {"language": lang}, "error", err)
                return err
            audit_log("repl", {"language": lang}, "success")
            return out if out else "(JavaScript REPL executed successfully, no output)"
        except subprocess.TimeoutExpired:
            err = f"Error: JavaScript REPL timed out after {timeout} seconds."
            audit_log("repl", {"language": lang}, "error", err)
            return err
        except Exception as exc:
            err = f"Error in JavaScript REPL: {exc}"
            audit_log("repl", {"language": lang}, "error", err)
            return err

    res = await _exec_python_repl(code, reset=bool(reset), timeout=timeout)
    status = "error" if res.startswith("Error") else "success"
    audit_log("repl", {"language": lang, "reset": bool(reset)}, status)
    return res

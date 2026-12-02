import ast
import io
import json
import os
import re
import shutil
import subprocess
import sys
import time
import tokenize
import uuid
from collections import deque
from pathlib import Path
from typing import Callable, Dict, List, Optional, Set, Tuple

from tools.base import YOLO_HOME, audit_log, resolve_and_verify_path
from tools.codebase_ops import notify_file_changed
from tools.lsp_ops import (
    _JS_EXTENSIONS,
    _SHELL_EXTENSIONS,
    _collect_diagnostics,
    _is_shell_file,
    _iter_workspace_files,
    _symbol_matches,
    _symbols_for_file,
)
from tools.registry import register_tool

REFACTOR_CHECKPOINT_DIR = YOLO_HOME / "refactor_checkpoints"

_SENSITIVE_SINKS = {
    "eval",
    "exec",
    "system",
    "popen",
    "Popen",
    "run",
    "call",
    "check_output",
    "check_call",
}


def _rel_path(path: Path, root: Path) -> str:
    try:
        return str(path.resolve().relative_to(root.resolve()))
    except Exception:
        return str(path)


def _resolve_python_module_to_file(
    module_name: str, current_file: Path, root: Path, level: int = 0
) -> Optional[Path]:
    """Resolve a Python absolute or relative module import to a workspace file if one exists."""
    base_dir = current_file.parent
    if level > 0:
        for _ in range(level - 1):
            base_dir = base_dir.parent
        rel_parts = module_name.split(".") if module_name else []
        candidate_base = base_dir.joinpath(*rel_parts) if rel_parts else base_dir
        for candidate in (
            candidate_base.with_suffix(".py"),
            candidate_base / "__init__.py",
        ):
            if candidate.is_file() and candidate.resolve().is_relative_to(root.resolve()):
                return candidate.resolve()
        return None

    if not module_name:
        return None
    parts = module_name.split(".")
    for search_base in (root, current_file.parent):
        candidate_base = search_base.joinpath(*parts)
        for candidate in (
            candidate_base.with_suffix(".py"),
            candidate_base / "__init__.py",
        ):
            if candidate.is_file() and candidate.resolve().is_relative_to(root.resolve()):
                return candidate.resolve()
    return None


def _resolve_relative_script_import(
    specifier: str, current_file: Path, root: Path
) -> Optional[Path]:
    """Resolve JS/TS or Shell import/source specifier to a workspace file."""
    spec = specifier.strip().strip("'\"")
    if not spec:
        return None
    search_bases = [current_file.parent, root]
    exts = ["", ".js", ".ts", ".tsx", ".jsx", ".mjs", ".cjs", ".sh", ".bash", "/index.js", "/index.ts"]
    for base in search_bases:
        for ext in exts:
            candidate = (base / f"{spec}{ext}").resolve()
            if candidate.is_file() and candidate.is_relative_to(root.resolve()):
                return candidate
    return None


def _extract_file_dependencies(
    file_path: Path, root: Path
) -> Tuple[List[str], List[str], List[str]]:
    """Return (workspace_dep_rel_paths, external_modules, imported_symbols) for a source file."""
    try:
        source = file_path.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return [], [], []

    suffix = file_path.suffix.lower()
    local_deps: List[str] = []
    external_deps: List[str] = []
    imported_symbols: List[str] = []

    if suffix in {".py", ".pyi"}:
        try:
            tree = ast.parse(source, filename=str(file_path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        resolved = _resolve_python_module_to_file(alias.name, file_path, root, 0)
                        if resolved:
                            local_deps.append(_rel_path(resolved, root))
                        else:
                            external_deps.append(alias.name.split(".")[0])
                        imported_symbols.append(alias.asname or alias.name.split(".")[-1])
                elif isinstance(node, ast.ImportFrom):
                    mod = node.module or ""
                    resolved = _resolve_python_module_to_file(mod, file_path, root, node.level or 0)
                    if resolved:
                        local_deps.append(_rel_path(resolved, root))
                    else:
                        # Also check if `from pkg import submodule` points to `pkg/submodule.py`
                        matched_sub = False
                        for alias in node.names:
                            sub_mod = f"{mod}.{alias.name}" if mod else alias.name
                            sub_res = _resolve_python_module_to_file(
                                sub_mod, file_path, root, node.level or 0
                            )
                            if sub_res:
                                local_deps.append(_rel_path(sub_res, root))
                                matched_sub = True
                        if not matched_sub and mod:
                            external_deps.append(mod.split(".")[0])
                    for alias in node.names:
                        imported_symbols.append(alias.asname or alias.name)
        except SyntaxError:
            pass
    elif suffix in _JS_EXTENSIONS:
        for match in re.finditer(
            r"(?:import|export)\s+(?:([^'\"\n]+?)\s+from\s+)?['\"]([^'\"]+)['\"]|require\(\s*['\"]([^'\"]+)['\"]\s*\)",
            source,
        ):
            clause, spec1, spec2 = match.group(1), match.group(2), match.group(3)
            spec = spec1 or spec2 or ""
            if clause:
                for sym in re.findall(r"\b([A-Za-z_$][A-Za-z0-9_$]*)\b", clause):
                    if sym not in {"as", "from", "type", "default"}:
                        imported_symbols.append(sym)
            if spec.startswith(".") or spec.startswith("/"):
                resolved = _resolve_relative_script_import(spec, file_path, root)
                if resolved:
                    local_deps.append(_rel_path(resolved, root))
            elif spec:
                external_deps.append(spec.split("/")[0])
    elif _is_shell_file(file_path, source):
        for raw_line in source.splitlines():
            clean = re.sub(r"#.*$", "", raw_line).strip()
            m = re.match(r"^(?:source|\.)\s+([^\s;]+)", clean)
            if m:
                target_spec = m.group(1).strip("'\"")
                resolved = _resolve_relative_script_import(target_spec, file_path, root)
                if resolved:
                    local_deps.append(_rel_path(resolved, root))
                else:
                    external_deps.append(target_spec)

    self_rel = _rel_path(file_path, root)
    local_clean = [d for d in dict.fromkeys(local_deps) if d != self_rel]
    return (
        local_clean,
        list(dict.fromkeys(external_deps)),
        list(dict.fromkeys(imported_symbols)),
    )


def build_workspace_dependency_map(root: Path) -> Dict[str, dict]:
    """Build forward and reverse cross-file dependency maps across the workspace."""
    files = _iter_workspace_files(root, max_files=800)
    forward: Dict[str, List[str]] = {}
    reverse: Dict[str, List[str]] = {}
    external: Dict[str, List[str]] = {}
    symbols: Dict[str, List[str]] = {}

    for fpath in files:
        rel = _rel_path(fpath, root)
        loc, ext, syms = _extract_file_dependencies(fpath, root)
        forward[rel] = loc
        external[rel] = ext
        symbols[rel] = syms
        reverse.setdefault(rel, [])

    for src, targets in forward.items():
        for dst in targets:
            reverse.setdefault(dst, [])
            if src not in reverse[dst]:
                reverse[dst].append(src)

    return {
        "forward": forward,
        "reverse": reverse,
        "external": external,
        "imported_symbols": symbols,
    }


def _find_dependency_cycles(forward: Dict[str, List[str]]) -> List[List[str]]:
    visited: Set[str] = set()
    stack: List[str] = []
    on_stack: Set[str] = set()
    cycles: List[List[str]] = []
    seen_cycle_keys: Set[Tuple[str, ...]] = set()

    def dfs(node: str) -> None:
        visited.add(node)
        stack.append(node)
        on_stack.add(node)
        for nbr in forward.get(node, []):
            if nbr not in visited:
                dfs(nbr)
            elif nbr in on_stack:
                idx = stack.index(nbr)
                cycle = stack[idx:] + [nbr]
                norm = tuple(sorted(cycle[:-1]))
                if norm not in seen_cycle_keys:
                    seen_cycle_keys.add(norm)
                    cycles.append(cycle)
        stack.pop()
        on_stack.remove(node)

    for n in sorted(forward.keys()):
        if n not in visited:
            dfs(n)
    return cycles


def _transitive_dependents(reverse: Dict[str, List[str]], start_rel: str) -> List[str]:
    visited: List[str] = []
    queue = deque(reverse.get(start_rel, []))
    seen = {start_rel}
    while queue:
        curr = queue.popleft()
        if curr in seen:
            continue
        seen.add(curr)
        visited.append(curr)
        for nxt in reverse.get(curr, []):
            if nxt not in seen:
                queue.append(nxt)
    return visited


@register_tool()
def dependency_graph(
    path: str = ".",
    target_file: str = "",
    confirm_func: Optional[Callable] = None,
) -> str:
    """
    Build a cross-file dependency map across Python, Blender Python, JavaScript/TypeScript, and Shell files.
    Shows direct imports, reverse dependents, transitive change impact, external packages, and circular dependencies.
    """
    try:
        resolved_root = resolve_and_verify_path(path, confirm_func)
        if resolved_root.is_file():
            target_file = target_file or str(resolved_root)
            resolved_root = Path.cwd().resolve()

        dep_map = build_workspace_dependency_map(resolved_root)
        forward = dep_map["forward"]
        reverse = dep_map["reverse"]
        external = dep_map["external"]
        imp_syms = dep_map["imported_symbols"]
        cycles = _find_dependency_cycles(forward)

        if target_file:
            target_resolved = resolve_and_verify_path(target_file, confirm_func)
            rel_target = _rel_path(target_resolved, resolved_root)
            if rel_target not in forward and target_resolved.is_file():
                loc, ext, syms = _extract_file_dependencies(target_resolved, resolved_root)
                forward[rel_target] = loc
                external[rel_target] = ext
                imp_syms[rel_target] = syms

            direct_deps = forward.get(rel_target, [])
            direct_rev = reverse.get(rel_target, [])
            transitive_rev = _transitive_dependents(reverse, rel_target)
            ext_deps = external.get(rel_target, [])
            syms = imp_syms.get(rel_target, [])

            lines = [
                f"### Dependency Map for `{rel_target}`",
                f"- **Direct Workspace Dependencies ({len(direct_deps)})**: "
                + (", ".join(f"`{d}`" for d in direct_deps) if direct_deps else "none"),
                f"- **External Packages ({len(ext_deps)})**: "
                + (", ".join(f"`{e}`" for e in ext_deps) if ext_deps else "none"),
                f"- **Imported Symbols ({len(syms)})**: "
                + (", ".join(f"`{s}`" for s in syms[:25]) if syms else "none"),
                f"- **Direct Reverse Dependents ({len(direct_rev)})**: "
                + (", ".join(f"`{r}`" for r in direct_rev) if direct_rev else "none"),
                f"- **Transitive Impact ({len(transitive_rev)} files affected)**: "
                + (", ".join(f"`{t}`" for t in transitive_rev[:30]) if transitive_rev else "none"),
            ]
            target_cycles = [c for c in cycles if rel_target in c]
            if target_cycles:
                lines.append("- **Circular Dependencies Involving File**:")
                for cyc in target_cycles:
                    lines.append("  - " + " -> ".join(f"`{n}`" for n in cyc))

            audit_log(
                "dependency_graph",
                {"path": path, "target_file": rel_target},
                "success",
            )
            return "\n".join(lines)

        total_files = len(forward)
        total_edges = sum(len(v) for v in forward.values())
        hubs = sorted(
            reverse.items(), key=lambda kv: len(kv[1]), reverse=True
        )
        top_hubs = [(k, len(v)) for k, v in hubs if len(v) > 0][:15]
        all_external = sorted({pkg for pkgs in external.values() for pkg in pkgs})

        lines = [
            f"### Workspace Cross-File Dependency Graph (`{resolved_root}`)",
            f"- **Indexed Source Files**: {total_files}",
            f"- **Cross-File Dependency Edges**: {total_edges}",
            f"- **External Packages Referenced ({len(all_external)})**: "
            + (", ".join(f"`{p}`" for p in all_external[:25]) if all_external else "none"),
        ]
        if top_hubs:
            lines.append("\n#### Most Depended-On Modules (Reverse Dependents)")
            for mod, cnt in top_hubs:
                dependents_preview = ", ".join(f"`{d}`" for d in reverse[mod][:6])
                lines.append(f"- `{mod}` ({cnt} dependents: {dependents_preview})")

        if cycles:
            lines.append(f"\n#### Circular Dependencies Detected ({len(cycles)})")
            for cyc in cycles[:10]:
                lines.append("- " + " -> ".join(f"`{n}`" for n in cyc))
        else:
            lines.append("\n- **Circular Dependencies**: None detected")

        audit_log(
            "dependency_graph",
            {"path": path, "files": total_files, "edges": total_edges},
            "success",
        )
        return "\n".join(lines)
    except Exception as e:
        audit_log("dependency_graph", {"path": path, "target_file": target_file}, "error", str(e))
        return f"Error building dependency graph: {e}"


def _is_test_file_path(rel_path: str) -> bool:
    p = Path(rel_path)
    name = p.name.lower()
    if any(part.lower() in {"tests", "test", "__tests__"} for part in p.parts):
        if name.startswith("test_") or name.endswith(("_test.py", ".test.js", ".test.ts", ".spec.js", ".spec.ts")):
            return True
    return (
        name.startswith("test_")
        or name.endswith("_test.py")
        or name.endswith(".test.js")
        or name.endswith(".test.ts")
        or name.endswith(".spec.js")
        or name.endswith(".spec.ts")
    )


def _discover_git_changed_files(root: Path) -> List[str]:
    try:
        proc = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=5,
        )
        if proc.returncode != 0:
            return []
        changed: List[str] = []
        for raw_line in proc.stdout.splitlines():
            if len(raw_line) < 4:
                continue
            path_part = raw_line[3:].strip()
            if " -> " in path_part:
                path_part = path_part.split(" -> ")[-1].strip()
            candidate = (root / path_part).resolve()
            if candidate.is_file():
                changed.append(_rel_path(candidate, root))
        return list(dict.fromkeys(changed))
    except Exception:
        return []


@register_tool()
def detect_affected_tests(
    changed_files: Optional[List[str]] = None,
    symbol: str = "",
    run_tests: bool = False,
    confirm_func: Optional[Callable] = None,
) -> str:
    """
    Automatically detect unit/integration tests and specific test functions affected by modified
    files or symbols using cross-file dependency mapping and AST call/reference analysis.
    Optionally executes pytest on the affected tests when `run_tests=True`.
    """
    try:
        root = Path.cwd().resolve()
        rel_changed: List[str] = []
        if changed_files:
            for cf in changed_files:
                resolved = resolve_and_verify_path(cf, confirm_func)
                if resolved.is_file():
                    rel_changed.append(_rel_path(resolved, root))
        else:
            rel_changed = _discover_git_changed_files(root)

        if not rel_changed and not symbol:
            return "No changed files or target symbol provided, and no modified files detected via git status."

        dep_map = build_workspace_dependency_map(root)
        reverse = dep_map["reverse"]

        affected_test_files: Dict[str, List[str]] = {}
        target_symbols: Set[str] = set()
        if symbol.strip():
            target_symbols.add(symbol.strip())

        for ch_file in rel_changed:
            if _is_test_file_path(ch_file):
                affected_test_files.setdefault(ch_file, []).append("directly modified test file")
            # Direct + transitive reverse dependents
            for dep in _transitive_dependents(reverse, ch_file):
                if _is_test_file_path(dep):
                    affected_test_files.setdefault(dep, []).append(f"imports `{ch_file}`")

            # Naming convention fallback (e.g., foo.py -> tests/test_foo.py)
            stem = Path(ch_file).stem
            for wf in _iter_workspace_files(root, max_files=800):
                wrel = _rel_path(wf, root)
                if _is_test_file_path(wrel) and (
                    wf.stem == f"test_{stem}" or wf.stem == f"{stem}_test" or stem in wf.stem
                ):
                    affected_test_files.setdefault(wrel, []).append(f"naming match for `{ch_file}`")

            # Collect top-level functions/classes in changed file
            ch_path = root / ch_file
            for s in _symbols_for_file(ch_path, root):
                if s["kind"] in {"function", "async_function", "class", "blender_class"}:
                    target_symbols.add(s["name"])

        # Scan workspace test files for references/calls to target_symbols
        matched_test_functions: List[str] = []
        for wf in _iter_workspace_files(root, max_files=800):
            wrel = _rel_path(wf, root)
            if not _is_test_file_path(wrel):
                continue
            syms = _symbols_for_file(wf, root)
            for s in syms:
                if not s["name"].startswith("test_"):
                    continue
                called = set(s.get("calls", []))
                overlap = called.intersection(target_symbols)
                if overlap:
                    affected_test_files.setdefault(wrel, []).append(
                        f"calls {', '.join(f'`{o}`' for o in sorted(overlap)[:4])}"
                    )
                    node_id = f"{wrel}::{s['qualname'].replace('.', '::')}"
                    if node_id not in matched_test_functions:
                        matched_test_functions.append(node_id)

        sorted_test_files = sorted(affected_test_files.keys())
        lines = ["### Affected Tests Detection"]
        if rel_changed:
            lines.append("- **Changed Files**: " + ", ".join(f"`{c}`" for c in rel_changed))
        if symbol:
            lines.append(f"- **Target Symbol**: `{symbol}`")

        if not sorted_test_files:
            lines.append("- **Affected Test Files**: None detected")
            audit_log(
                "detect_affected_tests",
                {"changed_files": rel_changed, "symbol": symbol, "matched": 0},
                "success",
            )
            return "\n".join(lines)

        lines.append(f"\n#### Affected Test Files ({len(sorted_test_files)})")
        for tf in sorted_test_files:
            reasons = list(dict.fromkeys(affected_test_files[tf]))
            lines.append(f"- `{tf}` ({'; '.join(reasons[:3])})")

        if matched_test_functions:
            lines.append(f"\n#### Matched Test Functions ({len(matched_test_functions[:30])})")
            for fn_id in matched_test_functions[:30]:
                lines.append(f"- `{fn_id}`")

        if run_tests and sorted_test_files:
            py_test_files = [tf for tf in sorted_test_files if tf.endswith(".py")]
            if py_test_files:
                cmd = [sys.executable, "-m", "pytest", "-q", *py_test_files]
                proc = subprocess.run(
                    cmd,
                    cwd=str(root),
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
                status_str = "PASSED" if proc.returncode == 0 else f"FAILED (exit {proc.returncode})"
                lines.append(f"\n#### Test Execution Result: **{status_str}**")
                combined_out = (proc.stdout + "\n" + proc.stderr).strip()
                lines.append(f"```text\n{combined_out[-2500:]}\n```")

        audit_log(
            "detect_affected_tests",
            {
                "changed_files": rel_changed,
                "symbol": symbol,
                "matched_files": len(sorted_test_files),
                "ran_tests": run_tests,
            },
            "success",
        )
        return "\n".join(lines)
    except Exception as e:
        audit_log(
            "detect_affected_tests",
            {"changed_files": changed_files, "symbol": symbol},
            "error",
            str(e),
        )
        return f"Error detecting affected tests: {e}"


def _analyze_python_function_data_flow(fn_node: ast.AST, source_lines: List[str]) -> dict:
    """Perform intra-procedural AST def-use, parameter-to-return provenance, and sink flow analysis."""
    assert isinstance(fn_node, (ast.FunctionDef, ast.AsyncFunctionDef))
    params: List[str] = [arg.arg for arg in fn_node.args.posonlyargs + fn_node.args.args + fn_node.args.kwonlyargs]
    if fn_node.args.vararg:
        params.append(fn_node.args.vararg.arg)
    if fn_node.args.kwarg:
        params.append(fn_node.args.kwarg.arg)

    defs: Dict[str, List[dict]] = {p: [{"line": fn_node.lineno, "source": "parameter", "deps": [p]}] for p in params}
    uses: Dict[str, List[dict]] = {p: [] for p in params}
    taint_deps: Dict[str, Set[str]] = {p: {p} for p in params}
    returns: List[dict] = []
    sink_flows: List[dict] = []

    def _names_loaded_in(expr: Optional[ast.AST]) -> List[str]:
        if expr is None:
            return []
        loaded: List[str] = []
        for sub in ast.walk(expr):
            if isinstance(sub, ast.Name) and isinstance(sub.ctx, ast.Load):
                loaded.append(sub.id)
        return list(dict.fromkeys(loaded))

    def _record_use(var_name: str, lineno: int, context: str) -> None:
        uses.setdefault(var_name, []).append({"line": lineno, "context": context})

    for stmt in ast.walk(fn_node):
        if isinstance(stmt, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            lineno = getattr(stmt, "lineno", fn_node.lineno)
            val_node = stmt.value
            rhs_names = _names_loaded_in(val_node)
            for rname in rhs_names:
                _record_use(rname, lineno, "assignment_rhs")

            targets: List[str] = []
            if isinstance(stmt, ast.Assign):
                for t in stmt.targets:
                    for sub in ast.walk(t):
                        if isinstance(sub, ast.Name) and isinstance(sub.ctx, ast.Store):
                            targets.append(sub.id)
            elif isinstance(stmt, (ast.AnnAssign, ast.AugAssign)):
                for sub in ast.walk(stmt.target):
                    if isinstance(sub, ast.Name) and isinstance(sub.ctx, ast.Store):
                        targets.append(sub.id)

            rhs_code = (
                source_lines[lineno - 1].strip()
                if 1 <= lineno <= len(source_lines)
                else ""
            )
            for tname in targets:
                defs.setdefault(tname, []).append(
                    {"line": lineno, "source": rhs_code, "deps": rhs_names}
                )
                propagated: Set[str] = {tname}
                for rname in rhs_names:
                    propagated.update(taint_deps.get(rname, {rname}))
                taint_deps.setdefault(tname, set()).update(propagated)

        elif isinstance(stmt, ast.For):
            lineno = getattr(stmt, "lineno", fn_node.lineno)
            iter_names = _names_loaded_in(stmt.iter)
            for iname in iter_names:
                _record_use(iname, lineno, "loop_iter")
            for sub in ast.walk(stmt.target):
                if isinstance(sub, ast.Name) and isinstance(sub.ctx, ast.Store):
                    defs.setdefault(sub.id, []).append(
                        {"line": lineno, "source": "for_loop_target", "deps": iter_names}
                    )
                    for iname in iter_names:
                        taint_deps.setdefault(sub.id, {sub.id}).update(
                            taint_deps.get(iname, {iname})
                        )

        elif isinstance(stmt, ast.Return):
            lineno = getattr(stmt, "lineno", fn_node.lineno)
            ret_names = _names_loaded_in(stmt.value)
            for rname in ret_names:
                _record_use(rname, lineno, "return")
            provenance: Set[str] = set()
            for rname in ret_names:
                provenance.update(taint_deps.get(rname, {rname}))
            expr_str = ""
            if stmt.value is not None:
                try:
                    expr_str = ast.unparse(stmt.value)
                except Exception:
                    expr_str = ""
            returns.append(
                {
                    "line": lineno,
                    "expr": expr_str or "None",
                    "vars": ret_names,
                    "origins": sorted(provenance),
                }
            )

        elif isinstance(stmt, ast.Call):
            lineno = getattr(stmt, "lineno", fn_node.lineno)
            callee = ""
            if isinstance(stmt.func, ast.Name):
                callee = stmt.func.id
            elif isinstance(stmt.func, ast.Attribute):
                callee = stmt.func.attr
            arg_names: List[str] = []
            for arg in list(stmt.args) + [kw.value for kw in stmt.keywords]:
                arg_names.extend(_names_loaded_in(arg))
            for aname in dict.fromkeys(arg_names):
                _record_use(aname, lineno, f"call:{callee or 'expr'}")
            if callee in _SENSITIVE_SINKS and arg_names:
                origins: Set[str] = set()
                for aname in arg_names:
                    origins.update(taint_deps.get(aname, {aname}))
                param_origins = [p for p in params if p in origins]
                sink_flows.append(
                    {
                        "line": lineno,
                        "sink": callee,
                        "args": list(dict.fromkeys(arg_names)),
                        "param_origins": param_origins,
                    }
                )

    unused_locals = [
        var
        for var, def_list in defs.items()
        if var not in params
        and not var.startswith("_")
        and len(uses.get(var, [])) == 0
    ]

    return {
        "name": fn_node.name,
        "line": fn_node.lineno,
        "params": params,
        "defs": defs,
        "uses": uses,
        "returns": returns,
        "unused_locals": unused_locals,
        "sink_flows": sink_flows,
    }


@register_tool()
def analyze_call_graph(
    file_path: str,
    symbol: str = "",
    mode: str = "both",
    depth: int = 3,
    confirm_func: Optional[Callable] = None,
) -> str:
    """
    Perform multi-hop call-graph traversal (upstream callers and downstream callees across workspace files)
    and AST data-flow analysis (def-use chains, parameter-to-return provenance, dead stores, and sink flows).
    `mode` may be 'call_graph', 'data_flow', or 'both'.
    """
    try:
        if mode not in {"call_graph", "data_flow", "both"}:
            return "Error: `mode` must be one of 'call_graph', 'data_flow', or 'both'."

        resolved = resolve_and_verify_path(file_path, confirm_func)
        if not resolved.is_file():
            return f"Error: File '{file_path}' does not exist."

        root = Path.cwd().resolve()
        max_depth = max(1, min(int(depth), 6))
        local_syms = _symbols_for_file(resolved, root)
        all_syms: List[dict] = list(local_syms)
        for wf in _iter_workspace_files(root, max_files=500):
            if wf.resolve() != resolved.resolve():
                all_syms.extend(_symbols_for_file(wf, root))

        callable_kinds = {"function", "async_function", "method", "blender_class"}
        if symbol:
            target_syms = [
                s for s in local_syms if _symbol_matches(s, symbol) and s["kind"] in callable_kinds
            ] or [
                s for s in all_syms if _symbol_matches(s, symbol) and s["kind"] in callable_kinds
            ]
        else:
            target_syms = [s for s in local_syms if s["kind"] in callable_kinds]

        if not target_syms:
            return f"No callable symbols found in `{file_path}`" + (f" matching `{symbol}`." if symbol else ".")

        out: List[str] = [f"### Code Intelligence Analysis for `{_rel_path(resolved, root)}`"]

        # 1. Call Graph Traversal
        if mode in {"call_graph", "both"}:
            out.append("\n#### Call-Graph Analysis")
            sym_by_name: Dict[str, List[dict]] = {}
            callers_of: Dict[str, List[dict]] = {}
            for s in all_syms:
                if s["kind"] not in callable_kinds:
                    continue
                sym_by_name.setdefault(s["name"], []).append(s)
                for alias in s.get("aliases", []):
                    sym_by_name.setdefault(alias, []).append(s)
                for callee in s.get("calls", []):
                    callers_of.setdefault(callee, []).append(s)

            for tsym in target_syms[:8]:
                out.append(
                    f"\n- **Target**: `{tsym['qualname']}` (`{tsym['file']}:{tsym['line']}`)"
                )

                # Upstream callers (multi-hop BFS)
                visited_up: Set[str] = {tsym["qualname"]}
                frontier_up: List[Tuple[dict, int]] = [(tsym, 0)]
                up_lines: List[str] = []
                while frontier_up:
                    curr, d = frontier_up.pop(0)
                    if d >= max_depth:
                        continue
                    lookup_keys = [curr["name"], *curr.get("aliases", [])]
                    for key in lookup_keys:
                        for caller in callers_of.get(key, []):
                            qname = caller["qualname"]
                            indent = "  " * (d + 1)
                            up_lines.append(
                                f"  {indent}<- `{qname}` (`{caller['file']}:{caller['line']}`)"
                            )
                            if qname not in visited_up:
                                visited_up.add(qname)
                                frontier_up.append((caller, d + 1))

                if up_lines:
                    out.append("  - **Upstream Callers**:")
                    out.extend(up_lines[:25])
                else:
                    out.append("  - **Upstream Callers**: none in workspace")

                # Downstream callees (multi-hop BFS)
                visited_down: Set[str] = {tsym["qualname"]}
                frontier_down: List[Tuple[dict, int]] = [(tsym, 0)]
                down_lines: List[str] = []
                while frontier_down:
                    curr, d = frontier_down.pop(0)
                    if d >= max_depth:
                        continue
                    indent = "  " * (d + 1)
                    for callee_name in curr.get("calls", []):
                        defs = sym_by_name.get(callee_name, [])
                        if defs:
                            primary = defs[0]
                            down_lines.append(
                                f"  {indent}-> `{primary['qualname']}` (`{primary['file']}:{primary['line']}`)"
                            )
                            if primary["qualname"] not in visited_down:
                                visited_down.add(primary["qualname"])
                                frontier_down.append((primary, d + 1))
                        else:
                            down_lines.append(f"  {indent}-> `{callee_name}` (external/built-in)")

                if down_lines:
                    out.append("  - **Downstream Callees**:")
                    out.extend(down_lines[:30])
                else:
                    out.append("  - **Downstream Callees**: none")

        # 2. Data-Flow Analysis
        if mode in {"data_flow", "both"}:
            out.append("\n#### Data-Flow Analysis")
            source = resolved.read_text(encoding="utf-8", errors="replace")
            if resolved.suffix.lower() in {".py", ".pyi"}:
                try:
                    tree = ast.parse(source, filename=str(resolved))
                    source_lines = source.splitlines()
                    fn_nodes: List[ast.AST] = []
                    for node in ast.walk(tree):
                        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                            if not symbol or node.name == symbol:
                                fn_nodes.append(node)

                    if not fn_nodes:
                        out.append(f"- No matching Python function AST found for `{symbol}`.")
                    for fn_node in fn_nodes[:8]:
                        df = _analyze_python_function_data_flow(fn_node, source_lines)
                        out.append(
                            f"\n- **Function `{df['name']}`** (line {df['line']}) — Parameters: "
                            + (", ".join(f"`{p}`" for p in df["params"]) if df["params"] else "none")
                        )
                        for var_name, def_sites in list(df["defs"].items())[:15]:
                            use_sites = df["uses"].get(var_name, [])
                            def_lines = ", ".join(str(d["line"]) for d in def_sites)
                            use_desc = (
                                ", ".join(f"L{u['line']} ({u['context']})" for u in use_sites[:6])
                                if use_sites
                                else "unused"
                            )
                            out.append(
                                f"  - `{var_name}`: defined at L{def_lines} -> used at {use_desc}"
                            )
                        if df["returns"]:
                            for ret in df["returns"]:
                                origins_str = (
                                    ", ".join(f"`{o}`" for o in ret["origins"])
                                    if ret["origins"]
                                    else "constant/literal"
                                )
                                out.append(
                                    f"  - **Return (L{ret['line']})**: `{ret['expr']}` <- flows from {origins_str}"
                                )
                        if df["unused_locals"]:
                            out.append(
                                "  - **Unused Local Assignments (Dead Stores)**: "
                                + ", ".join(f"`{u}`" for u in df["unused_locals"])
                            )
                        if df["sink_flows"]:
                            for sf in df["sink_flows"]:
                                out.append(
                                    f"  - **Sensitive Sink Flow (L{sf['line']})**: `{sf['sink']}` receives "
                                    f"{', '.join(f'`{a}`' for a in sf['args'])} "
                                    f"(parameter origins: {', '.join(f'`{p}`' for p in sf['param_origins']) or 'local'})"
                                )
                except SyntaxError as exc:
                    out.append(f"- Cannot run AST data-flow due to SyntaxError at line {exc.lineno}: {exc.msg}")
            else:
                # Regex def-use summary for JS/Shell
                lines = source.splitlines()
                var_defs: Dict[str, List[int]] = {}
                for lno, raw in enumerate(lines, start=1):
                    for m in re.finditer(
                        r"\b(?:const|let|var|export|local)?\s*([A-Za-z_][A-Za-z0-9_]*)\s*=",
                        raw,
                    ):
                        vname = m.group(1)
                        var_defs.setdefault(vname, []).append(lno)
                for vname, def_lnos in list(var_defs.items())[:15]:
                    use_lnos = [
                        i
                        for i, r in enumerate(lines, start=1)
                        if i not in def_lnos and re.search(rf"\b{re.escape(vname)}\b", r)
                    ]
                    out.append(
                        f"- `{vname}`: defined at L{', L'.join(map(str, def_lnos))} -> referenced at "
                        + (", ".join(f"L{u}" for u in use_lnos[:8]) if use_lnos else "unused")
                    )

        audit_log(
            "analyze_call_graph",
            {"file_path": file_path, "symbol": symbol, "mode": mode},
            "success",
        )
        return "\n".join(out)
    except Exception as e:
        audit_log(
            "analyze_call_graph",
            {"file_path": file_path, "symbol": symbol, "mode": mode},
            "error",
            str(e),
        )
        return f"Error analyzing call graph / data flow: {e}"


@register_tool()
def trace_execution(
    target: str,
    entry_expr: str = "",
    args: Optional[List[str]] = None,
    max_events: int = 200,
    confirm_func: Optional[Callable] = None,
) -> str:
    """
    Execute a Python script or function expression under `sys.settrace` and tie runtime execution
    events (calls, executed lines, local variable mutations, return values, and exceptions) back
    to exact `file:line` source lines.
    """
    try:
        resolved = resolve_and_verify_path(target, confirm_func)
        if not resolved.is_file():
            return f"Error: Target file '{target}' does not exist."

        root = Path.cwd().resolve()
        limit = max(10, min(int(max_events), 1000))
        rel_target = _rel_path(resolved, root)

        source_cache: Dict[str, List[str]] = {}

        def _get_source_line(fpath: str, lineno: int) -> str:
            if fpath not in source_cache:
                try:
                    source_cache[fpath] = Path(fpath).read_text(
                        encoding="utf-8", errors="replace"
                    ).splitlines()
                except Exception:
                    source_cache[fpath] = []
            lines = source_cache[fpath]
            if 1 <= lineno <= len(lines):
                return lines[lineno - 1].strip()
            return ""

        events: List[str] = []
        line_hits: Dict[str, int] = {}
        prev_locals: Dict[int, Dict[str, str]] = {}
        target_resolved_str = str(resolved.resolve())
        root_resolved_str = str(root)

        def _is_traced_file(filename: str) -> bool:
            if not filename or filename.startswith("<"):
                return False
            try:
                p = str(Path(filename).resolve())
            except Exception:
                return False
            if p == target_resolved_str:
                return True
            if p.startswith(root_resolved_str) and "/.venv/" not in p and "/site-packages/" not in p:
                return True
            return False

        def _short_repr(val: object) -> str:
            try:
                r = repr(val)
            except Exception:
                r = f"<{type(val).__name__}>"
            return r if len(r) <= 60 else r[:57] + "..."

        def _tracer(frame, event: str, arg):
            if len(events) >= limit:
                return None
            fname = frame.f_code.co_filename
            if not _is_traced_file(fname):
                return None

            rel_f = _rel_path(Path(fname), root)
            lineno = frame.f_lineno
            func_name = frame.f_code.co_name
            src_line = _get_source_line(fname, lineno)
            frame_id = id(frame)

            # Detect local variable changes from previous step in this frame
            curr_snap: Dict[str, str] = {}
            for k, v in list(frame.f_locals.items()):
                if not k.startswith("__"):
                    curr_snap[k] = _short_repr(v)
            old_snap = prev_locals.get(frame_id, {})
            diffs = [
                f"{k}={val}"
                for k, val in curr_snap.items()
                if old_snap.get(k) != val
            ]
            prev_locals[frame_id] = curr_snap
            diff_suffix = f"  [locals: {', '.join(diffs[:4])}]" if diffs else ""

            if event == "call":
                arg_pairs = [f"{k}={v}" for k, v in list(curr_snap.items())[:5]]
                events.append(
                    f"CALL      {rel_f}:{lineno} in `{func_name}({', '.join(arg_pairs)})` — `{src_line}`"
                )
            elif event == "line":
                loc_key = f"{rel_f}:{lineno}"
                line_hits[loc_key] = line_hits.get(loc_key, 0) + 1
                events.append(
                    f"LINE      {rel_f}:{lineno} (`{func_name}`) — `{src_line}`{diff_suffix}"
                )
            elif event == "return":
                events.append(
                    f"RETURN    {rel_f}:{lineno} (`{func_name}`) -> {_short_repr(arg)}{diff_suffix}"
                )
            elif event == "exception":
                exc_type, exc_val, _ = arg
                events.append(
                    f"EXCEPTION {rel_f}:{lineno} (`{func_name}`) ! {exc_type.__name__}: {exc_val} — `{src_line}`"
                )
            return _tracer

        stdout_buf = io.StringIO()
        stderr_buf = io.StringIO()
        old_argv = list(sys.argv)
        old_stdout, old_stderr = sys.stdout, sys.stderr
        old_path = list(sys.path)
        caught_exc: Optional[str] = None
        return_val_repr: Optional[str] = None

        code_text = resolved.read_text(encoding="utf-8", errors="replace")
        compiled = compile(code_text, str(resolved), "exec")
        exec_globals: Dict[str, object] = {
            "__name__": "__traced_module__" if entry_expr.strip() else "__main__",
            "__file__": str(resolved),
        }

        try:
            sys.argv = [str(resolved)] + (list(args) if args else [])
            if str(resolved.parent) not in sys.path:
                sys.path.insert(0, str(resolved.parent))
            if str(root) not in sys.path:
                sys.path.insert(0, str(root))
            sys.stdout = stdout_buf
            sys.stderr = stderr_buf

            if entry_expr.strip():
                exec(compiled, exec_globals)
                sys.settrace(_tracer)
                ret_val = eval(entry_expr, exec_globals)
                sys.settrace(None)
                return_val_repr = _short_repr(ret_val)
            else:
                sys.settrace(_tracer)
                exec(compiled, exec_globals)
                sys.settrace(None)
        except BaseException as exc:
            sys.settrace(None)
            caught_exc = f"{type(exc).__name__}: {exc}"
        finally:
            sys.settrace(None)
            sys.argv = old_argv
            sys.stdout = old_stdout
            sys.stderr = old_stderr
            sys.path = old_path

        out = [f"### Runtime Source Trace for `{rel_target}`"]
        if entry_expr.strip():
            out.append(f"- **Entry Expression**: `{entry_expr}`")
        if return_val_repr is not None:
            out.append(f"- **Return Value**: `{return_val_repr}`")
        if caught_exc:
            out.append(f"- **Uncaught Exception**: `{caught_exc}`")

        out.append(f"\n#### Trace Events ({len(events)} captured)")
        if events:
            out.append("```text")
            out.extend(events)
            out.append("```")
        else:
            out.append("- No trace events recorded.")

        if line_hits:
            hotspots = sorted(line_hits.items(), key=lambda kv: kv[1], reverse=True)[:10]
            out.append("\n#### Line Execution Counts (Hotspots)")
            for loc, cnt in hotspots:
                out.append(f"- `{loc}`: {cnt} hit(s)")

        captured_out = stdout_buf.getvalue().strip()
        if captured_out:
            out.append(f"\n#### Captured Stdout\n```text\n{captured_out[:1500]}\n```")

        audit_log(
            "trace_execution",
            {"target": rel_target, "entry_expr": entry_expr, "events": len(events)},
            "success",
        )
        return "\n".join(out)
    except Exception as e:
        audit_log(
            "trace_execution",
            {"target": target, "entry_expr": entry_expr},
            "error",
            str(e),
        )
        return f"Error tracing execution: {e}"


def _create_refactor_checkpoint(
    action: str, files: List[Path], root: Path
) -> Tuple[str, Path]:
    REFACTOR_CHECKPOINT_DIR.mkdir(parents=True, exist_ok=True)
    checkpoint_id = f"chk_{int(time.time() * 1000)}_{uuid.uuid4().hex[:6]}"
    chk_path = REFACTOR_CHECKPOINT_DIR / f"{checkpoint_id}.json"
    snapshots: Dict[str, Optional[str]] = {}
    for fpath in files:
        resolved = fpath.resolve()
        if resolved.is_file():
            snapshots[str(resolved)] = resolved.read_text(encoding="utf-8", errors="replace")
        else:
            snapshots[str(resolved)] = None

    payload = {
        "checkpoint_id": checkpoint_id,
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "action": action,
        "workspace": str(root.resolve()),
        "files": snapshots,
    }
    chk_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return checkpoint_id, chk_path


def _restore_checkpoint(checkpoint_id: str = "") -> Tuple[bool, str, List[str]]:
    REFACTOR_CHECKPOINT_DIR.mkdir(parents=True, exist_ok=True)
    if checkpoint_id:
        chk_file = REFACTOR_CHECKPOINT_DIR / f"{checkpoint_id}.json"
        if not chk_file.is_file():
            return False, f"Checkpoint `{checkpoint_id}` not found.", []
    else:
        chk_files = sorted(
            REFACTOR_CHECKPOINT_DIR.glob("chk_*.json"),
            key=lambda p: p.stat().st_mtime_ns,
            reverse=True,
        )
        if not chk_files:
            return False, "No refactoring checkpoints available to roll back.", []
        chk_file = chk_files[0]

    data = json.loads(chk_file.read_text(encoding="utf-8"))
    cid = data.get("checkpoint_id", chk_file.stem)
    restored: List[str] = []
    for abs_path_str, original_content in data.get("files", {}).items():
        p = Path(abs_path_str)
        if original_content is None:
            if p.is_file():
                p.unlink()
        else:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(original_content, encoding="utf-8")
            notify_file_changed(p)
        restored.append(abs_path_str)
    return True, cid, restored


def _rename_symbol_in_python_source(source: str, old_name: str, new_name: str) -> Tuple[str, int]:
    """Use Python's tokenizer to rename only exact `NAME` tokens (never touching comments or string literals)."""
    try:
        tokens = list(tokenize.generate_tokens(io.StringIO(source).readline))
    except tokenize.TokenError:
        return source, 0

    lines = source.splitlines(keepends=True)
    if not lines:
        return source, 0

    # Collect (line_idx_0, start_col, end_col) in reverse order so column offsets stay valid
    replacements: List[Tuple[int, int, int]] = []
    for tok in tokens:
        if tok.type == tokenize.NAME and tok.string == old_name:
            s_row, s_col = tok.start
            e_row, e_col = tok.end
            if s_row == e_row and 1 <= s_row <= len(lines):
                replacements.append((s_row - 1, s_col, e_col))

    if not replacements:
        return source, 0

    for row_idx, s_col, e_col in reversed(replacements):
        line_str = lines[row_idx]
        lines[row_idx] = line_str[:s_col] + new_name + line_str[e_col:]

    return "".join(lines), len(replacements)


def _rename_symbol_in_script_source(source: str, old_name: str, new_name: str) -> Tuple[str, int]:
    """Rename identifier tokens in JS/TS or Shell while skipping full-line comments."""
    pattern = re.compile(rf"\b{re.escape(old_name)}\b")
    count = 0
    new_lines: List[str] = []
    for raw_line in source.splitlines(keepends=True):
        stripped = raw_line.lstrip()
        if stripped.startswith("#") or stripped.startswith("//"):
            new_lines.append(raw_line)
            continue
        replaced, n = pattern.subn(new_name, raw_line)
        count += n
        new_lines.append(replaced)
    return "".join(new_lines), count


def _extract_python_function_helper(
    source: str, start_line: int, end_line: int, new_name: str
) -> Tuple[str, str]:
    """Extract lines `start_line..end_line` into a helper function `new_name`, computing parameters & return values."""
    lines = source.splitlines()
    if start_line < 1 or end_line < start_line or end_line > len(lines):
        raise ValueError(
            f"Invalid line range {start_line}..{end_line} (file has {len(lines)} lines)."
        )

    tree = ast.parse(source)
    enclosing_fn: Optional[ast.AST] = None
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            end_l = getattr(node, "end_lineno", node.lineno)
            if node.lineno < start_line and end_line <= end_l:
                if enclosing_fn is None or node.lineno > enclosing_fn.lineno:
                    enclosing_fn = node

    extracted_raw = lines[start_line - 1 : end_line]
    non_empty = [l for l in extracted_raw if l.strip()]
    if not non_empty:
        raise ValueError("Selected line range contains no executable statements.")

    min_indent = min(len(l) - len(l.lstrip()) for l in non_empty)
    dedented_lines = [
        (l[min_indent:] if len(l) >= min_indent else l) for l in extracted_raw
    ]
    block_src = "\n".join(dedented_lines)
    block_tree = ast.parse(block_src)

    loaded_in_block: List[str] = []
    stored_in_block: List[str] = []
    for node in ast.walk(block_tree):
        if isinstance(node, ast.Name):
            if isinstance(node.ctx, ast.Load) and node.id not in loaded_in_block:
                loaded_in_block.append(node.id)
            elif isinstance(node.ctx, ast.Store) and node.id not in stored_in_block:
                stored_in_block.append(node.id)

    before_Defined: Set[str] = set()
    after_Loaded: Set[str] = set()
    if enclosing_fn is not None and isinstance(enclosing_fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
        for arg in (
            enclosing_fn.args.posonlyargs
            + enclosing_fn.args.args
            + enclosing_fn.args.kwonlyargs
        ):
            before_Defined.add(arg.arg)
        for node in ast.walk(enclosing_fn):
            lineno = getattr(node, "lineno", 0)
            if isinstance(node, ast.Name):
                if lineno < start_line and isinstance(node.ctx, ast.Store):
                    before_Defined.add(node.id)
                elif lineno > end_line and isinstance(node.ctx, ast.Load):
                    after_Loaded.add(node.id)
    else:
        for node in ast.walk(tree):
            lineno = getattr(node, "lineno", 0)
            if isinstance(node, ast.Name):
                if lineno < start_line and isinstance(node.ctx, ast.Store):
                    before_Defined.add(node.id)
                elif lineno > end_line and isinstance(node.ctx, ast.Load):
                    after_Loaded.add(node.id)

    helper_params = [v for v in loaded_in_block if v in before_Defined]
    returned_vars = [v for v in stored_in_block if v in after_Loaded]

    helper_indent = ""
    insert_at_idx = start_line - 1
    if enclosing_fn is not None:
        fn_line = lines[enclosing_fn.lineno - 1]
        helper_indent = " " * (len(fn_line) - len(fn_line.lstrip()))
        insert_at_idx = enclosing_fn.lineno - 1

    helper_lines = [f"{helper_indent}def {new_name}({', '.join(helper_params)}):"]
    for dl in dedented_lines:
        helper_lines.append(f"{helper_indent}    {dl}" if dl.strip() else "")
    if returned_vars:
        helper_lines.append(f"{helper_indent}    return {', '.join(returned_vars)}")
    helper_lines.append("")

    call_indent = " " * min_indent
    call_expr = f"{new_name}({', '.join(helper_params)})"
    if returned_vars:
        call_line = f"{call_indent}{', '.join(returned_vars)} = {call_expr}"
    else:
        call_line = f"{call_indent}{call_expr}"

    updated_lines = (
        lines[:insert_at_idx]
        + helper_lines
        + lines[insert_at_idx : start_line - 1]
        + [call_line]
        + lines[end_line:]
    )
    new_source = "\n".join(updated_lines) + ("\n" if source.endswith("\n") else "")
    summary = (
        f"Extracted `{new_name}({', '.join(helper_params)})`"
        + (f" returning `{', '.join(returned_vars)}`" if returned_vars else "")
    )
    return new_source, summary


@register_tool()
def refactor_code(
    action: str,
    file_path: str = ".",
    symbol: str = "",
    new_name: str = "",
    edits: Optional[List[dict]] = None,
    start_line: int = 0,
    end_line: int = 0,
    checkpoint_id: str = "",
    verify_tests: bool = False,
    confirm_func: Optional[Callable] = None,
) -> str:
    """
    Perform safe, transactional automated refactoring with pre-change checkpoints, syntax validation,
    optional affected-test verification, and automatic rollback on failure.
    Supported actions: 'rename_symbol', 'batch_edit', 'extract_function', 'rollback', 'list_checkpoints'.
    """
    valid_actions = {
        "rename_symbol",
        "batch_edit",
        "extract_function",
        "rollback",
        "list_checkpoints",
    }
    if action not in valid_actions:
        err = f"Error: Unsupported refactor action '{action}'. Must be one of {sorted(valid_actions)}."
        audit_log("refactor_code", {"action": action}, "error", err)
        return err

    root = Path.cwd().resolve()

    if action == "list_checkpoints":
        REFACTOR_CHECKPOINT_DIR.mkdir(parents=True, exist_ok=True)
        chk_files = sorted(
            REFACTOR_CHECKPOINT_DIR.glob("chk_*.json"),
            key=lambda p: p.stat().st_mtime_ns,
            reverse=True,
        )
        audit_log("refactor_code", {"action": action, "count": len(chk_files)}, "success")
        if not chk_files:
            return "No refactoring checkpoints saved."
        lines = [f"### Refactoring Checkpoints ({len(chk_files[:20])} shown)"]
        for cf in chk_files[:20]:
            try:
                data = json.loads(cf.read_text(encoding="utf-8"))
                cid = data.get("checkpoint_id", cf.stem)
                ts = data.get("timestamp", "")
                act = data.get("action", "")
                fcount = len(data.get("files", {}))
                lines.append(f"- `{cid}` ({ts}) — action=`{act}`, files={fcount}")
            except Exception:
                continue
        return "\n".join(lines)

    if action == "rollback":
        ok, cid_or_msg, restored = _restore_checkpoint(checkpoint_id.strip())
        if not ok:
            audit_log("refactor_code", {"action": "rollback", "checkpoint_id": checkpoint_id}, "error", cid_or_msg)
            return f"Error rolling back: {cid_or_msg}"
        rel_restored = [_rel_path(Path(p), root) for p in restored]
        audit_log(
            "refactor_code",
            {"action": "rollback", "checkpoint_id": cid_or_msg, "files": rel_restored},
            "success",
        )
        return (
            f"Successfully rolled back to checkpoint `{cid_or_msg}`. "
            f"Restored {len(rel_restored)} file(s): " + ", ".join(f"`{r}`" for r in rel_restored)
        )

    try:
        modified_files: List[Path] = []
        created_cid = ""
        summary_details: List[str] = []

        if action == "rename_symbol":
            old_sym = symbol.strip()
            target_new = new_name.strip()
            if not old_sym or not target_new:
                return "Error: Both `symbol` and `new_name` are required for `rename_symbol`."
            if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", target_new):
                return f"Error: `{target_new}` is not a valid identifier."

            resolved_target = resolve_and_verify_path(file_path, confirm_func)
            candidate_files = (
                [resolved_target]
                if resolved_target.is_file()
                else _iter_workspace_files(resolved_target, max_files=500)
            )

            planned_updates: List[Tuple[Path, str, int]] = []
            for cf in candidate_files:
                try:
                    src = cf.read_text(encoding="utf-8", errors="replace")
                except Exception:
                    continue
                if old_sym not in src:
                    continue
                if cf.suffix.lower() in {".py", ".pyi"}:
                    updated_src, cnt = _rename_symbol_in_python_source(src, old_sym, target_new)
                else:
                    updated_src, cnt = _rename_symbol_in_script_source(src, old_sym, target_new)
                if cnt > 0 and updated_src != src:
                    planned_updates.append((cf, updated_src, cnt))

            if not planned_updates:
                return f"No occurrences of symbol `{old_sym}` found to rename."

            created_cid, _ = _create_refactor_checkpoint(
                f"rename_symbol:{old_sym}->{target_new}",
                [p for p, _, _ in planned_updates],
                root,
            )
            for cf, updated_src, cnt in planned_updates:
                cf.write_text(updated_src, encoding="utf-8")
                modified_files.append(cf)
                summary_details.append(f"`{_rel_path(cf, root)}` ({cnt} replacement(s))")

        elif action == "batch_edit":
            if not edits or not isinstance(edits, list):
                return "Error: `edits` must be a non-empty list of `{file_path, old_text, new_text}` dicts."

            target_paths: List[Path] = []
            for item in edits:
                fp = item.get("file_path") or file_path
                rp = resolve_and_verify_path(fp, confirm_func)
                if not rp.is_file():
                    return f"Error: File '{fp}' does not exist."
                if rp not in target_paths:
                    target_paths.append(rp)

            created_cid, _ = _create_refactor_checkpoint("batch_edit", target_paths, root)

            for item in edits:
                fp = item.get("file_path") or file_path
                old_text = item.get("old_text", "")
                new_text = item.get("new_text", "")
                rp = resolve_and_verify_path(fp, confirm_func)
                current = rp.read_text(encoding="utf-8")
                occurrences = current.count(old_text)
                if not old_text or occurrences == 0:
                    _restore_checkpoint(created_cid)
                    return (
                        f"Error: `old_text` not found in `{_rel_path(rp, root)}`. "
                        f"Transaction rolled back to `{created_cid}`."
                    )
                if occurrences > 1:
                    _restore_checkpoint(created_cid)
                    return (
                        f"Error: `old_text` is ambiguous ({occurrences} matches) in `{_rel_path(rp, root)}`. "
                        f"Transaction rolled back to `{created_cid}`."
                    )
                rp.write_text(current.replace(old_text, new_text, 1), encoding="utf-8")
                if rp not in modified_files:
                    modified_files.append(rp)
                summary_details.append(f"`{_rel_path(rp, root)}` edited")

        elif action == "extract_function":
            target_new = new_name.strip()
            if not target_new or not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", target_new):
                return "Error: A valid function identifier `new_name` is required for `extract_function`."
            rp = resolve_and_verify_path(file_path, confirm_func)
            if not rp.is_file():
                return f"Error: File '{file_path}' does not exist."

            created_cid, _ = _create_refactor_checkpoint(
                f"extract_function:{target_new}", [rp], root
            )
            src = rp.read_text(encoding="utf-8")
            updated_src, extract_desc = _extract_python_function_helper(
                src, int(start_line), int(end_line), target_new
            )
            rp.write_text(updated_src, encoding="utf-8")
            modified_files.append(rp)
            summary_details.append(f"`{_rel_path(rp, root)}` — {extract_desc}")

        # Validate syntax across all modified files
        validation_errors: List[str] = []
        for mf in modified_files:
            src = mf.read_text(encoding="utf-8", errors="replace")
            diags = _collect_diagnostics(mf, src, root)
            syntax_errs = [d for d in diags if "SyntaxError" in d]
            validation_errors.extend(syntax_errs)

        if validation_errors:
            _restore_checkpoint(created_cid)
            err_msg = (
                f"Refactoring aborted and automatically rolled back to `{created_cid}` "
                "due to syntax validation errors:\n" + "\n".join(validation_errors)
            )
            audit_log("refactor_code", {"action": action, "rolled_back": created_cid}, "error", err_msg)
            return err_msg

        # Notify semantic index
        for mf in modified_files:
            notify_file_changed(mf)

        # Optional test verification with auto-rollback on test failure
        test_report = ""
        if verify_tests and modified_files:
            rel_mods = [_rel_path(mf, root) for mf in modified_files]
            test_out = detect_affected_tests(changed_files=rel_mods, run_tests=True)
            test_report = f"\n\n{test_out}"
            if "FAILED (exit" in test_out:
                _restore_checkpoint(created_cid)
                err_msg = (
                    f"Refactoring rolled back to `{created_cid}` because affected tests failed:"
                    f"{test_report}"
                )
                audit_log(
                    "refactor_code",
                    {"action": action, "rolled_back": created_cid, "reason": "test_failure"},
                    "error",
                )
                return err_msg

        audit_log(
            "refactor_code",
            {
                "action": action,
                "checkpoint_id": created_cid,
                "modified_files": [_rel_path(m, root) for m in modified_files],
            },
            "success",
        )
        return (
            f"### Refactoring Completed (`{action}`)\n"
            f"- **Checkpoint ID**: `{created_cid}` (use `refactor_code(action='rollback', checkpoint_id='{created_cid}')` to undo)\n"
            f"- **Modified Files ({len(modified_files)})**: " + ", ".join(summary_details)
            + test_report
        )
    except Exception as e:
        if "created_cid" in locals() and created_cid:
            _restore_checkpoint(created_cid)
        audit_log("refactor_code", {"action": action, "file_path": file_path}, "error", str(e))
        return f"Error during refactoring (rolled back if checkpoint created): {e}"

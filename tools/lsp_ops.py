import ast
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Callable, Dict, List, Optional, Set, Tuple

from tools.base import audit_log, resolve_and_verify_path
from tools.registry import register_tool

VALID_OPERATIONS = {
    "goToDefinition",
    "findReferences",
    "hover",
    "documentSymbol",
    "workspaceSymbol",
    "goToImplementation",
    "prepareCallHierarchy",
    "incomingCalls",
    "outgoingCalls",
    "diagnostics",
}

_SKIP_DIRS = {
    ".git",
    ".venv",
    "venv",
    "node_modules",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    "dist",
    "build",
}

_SOURCE_EXTENSIONS = {
    ".py",
    ".pyi",
    ".ts",
    ".tsx",
    ".js",
    ".jsx",
    ".mjs",
    ".cjs",
    ".sh",
    ".bash",
    ".zsh",
    ".rs",
    ".go",
    ".java",
    ".c",
    ".cpp",
    ".h",
    ".hpp",
}

_JS_EXTENSIONS = {".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"}
_SHELL_EXTENSIONS = {".sh", ".bash", ".zsh"}

_BLENDER_BASE_CLASSES = {
    "Operator",
    "bpy.types.Operator",
    "Macro",
    "bpy.types.Macro",
    "Panel",
    "bpy.types.Panel",
    "Menu",
    "bpy.types.Menu",
    "Header",
    "bpy.types.Header",
    "PropertyGroup",
    "bpy.types.PropertyGroup",
    "AddonPreferences",
    "bpy.types.AddonPreferences",
    "UIList",
    "bpy.types.UIList",
    " Gizmo",
    "bpy.types.Gizmo",
    "GizmoGroup",
    "bpy.types.GizmoGroup",
}

_BLENDER_PROP_TYPES = {
    "BoolProperty",
    "BoolVectorProperty",
    "IntProperty",
    "IntVectorProperty",
    "FloatProperty",
    "FloatVectorProperty",
    "StringProperty",
    "EnumProperty",
    "PointerProperty",
    "CollectionProperty",
}

_BLENDER_BUILTIN_DOCS: Dict[str, dict] = {
    "bpy.context": {
        "qualname": "bpy.context",
        "kind": "blender_builtin",
        "signature": "bpy.context: Context",
        "docstring": "Read-only access to the active Blender context (active_object, selected_objects, scene, view_layer, mode, area, region).",
    },
    "bpy.data": {
        "qualname": "bpy.data",
        "kind": "blender_builtin",
        "signature": "bpy.data: BlendData",
        "docstring": "Access to internal Blender file datablocks (objects, meshes, materials, scenes, collections, node_groups, images).",
    },
    "bpy.ops": {
        "qualname": "bpy.ops",
        "kind": "blender_builtin",
        "signature": "bpy.ops.<category>.<operator>(**kwargs)",
        "docstring": "Blender operator execution namespace. Operators map to classes defining `bl_idname = '<category>.<operator>'`.",
    },
    "bpy.types.Operator": {
        "qualname": "bpy.types.Operator",
        "kind": "blender_builtin",
        "signature": "class Operator(bpy_struct)",
        "docstring": "Base class for Blender operators. Requires `bl_idname` (e.g. 'object.my_op') and `bl_label`, plus `execute(self, context)` or `invoke(self, context, event)`.",
    },
    "bpy.types.Panel": {
        "qualname": "bpy.types.Panel",
        "kind": "blender_builtin",
        "signature": "class Panel(bpy_struct)",
        "docstring": "Base class for Blender UI panels. Requires `bl_label`, `bl_space_type`, `bl_region_type`, and `draw(self, context)`.",
    },
    "bpy.props": {
        "qualname": "bpy.props",
        "kind": "blender_builtin",
        "signature": "bpy.props.{StringProperty, IntProperty, FloatProperty, BoolProperty, EnumProperty, PointerProperty, CollectionProperty}",
        "docstring": "Blender RNA property definitions assigned via class annotations (`prop: bpy.props.FloatProperty(...)`).",
    },
    "bpy.utils.register_class": {
        "qualname": "bpy.utils.register_class",
        "kind": "blender_builtin",
        "signature": "bpy.utils.register_class(cls)",
        "docstring": "Register a Blender RNA subclass (Operator, Panel, Menu, PropertyGroup, AddonPreferences, UIList).",
    },
    "bpy.utils.unregister_class": {
        "qualname": "bpy.utils.unregister_class",
        "kind": "blender_builtin",
        "signature": "bpy.utils.unregister_class(cls)",
        "docstring": "Unregister a previously registered Blender RNA subclass.",
    },
    "bmesh": {
        "qualname": "bmesh",
        "kind": "blender_builtin",
        "signature": "import bmesh",
        "docstring": "Blender BMesh API for procedural mesh editing (`bmesh.new()`, `bmesh.from_edit_mesh(me)`, `bm.to_mesh(me)`).",
    },
    "mathutils": {
        "qualname": "mathutils",
        "kind": "blender_builtin",
        "signature": "from mathutils import Vector, Matrix, Euler, Quaternion, Color",
        "docstring": "Blender 3D math types (Vector, Matrix, Euler, Quaternion, Color, kdtree, bvhtree).",
    },
}

_JS_KEYWORDS = {
    "if", "else", "for", "while", "do", "switch", "case", "return", "throw",
    "try", "catch", "finally", "new", "typeof", "instanceof", "void", "delete",
    "await", "yield", "import", "export", "from", "class", "function", "super",
    "this", "const", "let", "var", "interface", "type", "enum",
}

_SHELL_KEYWORDS = {
    "if", "then", "else", "elif", "fi", "for", "in", "do", "done", "while",
    "until", "case", "esac", "function", "return", "exit", "local", "export",
    "readonly", "declare", "typeset", "shift", "unset", "true", "false",
    "echo", "printf", "read", "cd", "pwd", "test", "set", "trap", "source",
}


def _is_shell_file(file_path: Path, source: str = "") -> bool:
    if file_path.suffix.lower() in _SHELL_EXTENSIONS:
        return True
    if source.startswith("#!"):
        first_line = source.splitlines()[0].lower()
        return any(sh in first_line for sh in ("bash", "/sh", "zsh", "dash", "ksh"))
    return False


def _iter_workspace_files(root: Path, max_files: int = 500) -> List[Path]:
    files: List[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS and not d.startswith(".")]
        for fname in filenames:
            p = Path(dirpath) / fname
            if p.suffix.lower() in _SOURCE_EXTENSIONS:
                files.append(p)
                if len(files) >= max_files:
                    return files
    return files


def _extract_symbol_at_position(text: str, line: int, character: int) -> str:
    """Extract the identifier or Blender operator id at or near 1-based (line, character)."""
    lines = text.splitlines()
    if not lines:
        return ""
    line_idx = max(0, min(len(lines) - 1, line - 1))
    target_line = lines[line_idx]
    if not target_line:
        return ""

    col_idx = max(0, min(len(target_line) - 1, character - 1))

    # Check if cursor is on a `bpy.ops.<cat>.<name>` call or string `'cat.name'`
    for match in re.finditer(r"bpy\.ops\.([a-z0-9_]+\.[a-z0-9_]+)", target_line):
        if match.start() <= col_idx <= match.end():
            return match.group(1)

    for match in re.finditer(r"['\"]([a-z0-9_]+\.[a-z0-9_]+)['\"]", target_line):
        if match.start() <= col_idx <= match.end():
            return match.group(1)

    # Check if cursor is on a dotted `bpy.*` builtin expression
    for match in re.finditer(
        r"\bbpy\.(?:context|data|ops|props|types\.(?:Operator|Panel|Menu|PropertyGroup|AddonPreferences|UIList)|utils\.(?:register_class|unregister_class))\b",
        target_line,
    ):
        if match.start() <= col_idx <= match.end():
            return match.group(0)

    for match in re.finditer(r"[A-Za-z_][A-Za-z0-9_]*", target_line):
        if match.start() <= col_idx <= match.end():
            return match.group(0)

    decl_match = re.search(
        r"\b(?:def|class|function|interface|type|const|let|var|export)\s+([A-Za-z_][A-Za-z0-9_]*)",
        target_line,
    )
    if decl_match:
        return decl_match.group(1)

    sh_fn_match = re.search(r"^\s*(?:function\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*\(\)", target_line)
    if sh_fn_match:
        return sh_fn_match.group(1)

    first_ident = re.search(r"[A-Za-z_][A-Za-z0-9_]*", target_line)
    return first_ident.group(0) if first_ident else ""


def _unparse_expr(node: ast.AST) -> str:
    try:
        return ast.unparse(node)
    except Exception:
        if isinstance(node, ast.Name):
            return node.id
        if isinstance(node, ast.Attribute):
            return f"{_unparse_expr(node.value)}.{node.attr}"
        return ""


def _extract_python_calls(node: ast.AST) -> List[str]:
    """Extract called function names and Blender `bpy.ops.<cat>.<op>` operator IDs."""
    calls: List[str] = []
    for child in ast.walk(node):
        if isinstance(child, ast.Call):
            if isinstance(child.func, ast.Name):
                calls.append(child.func.id)
            elif isinstance(child.func, ast.Attribute):
                full_expr = _unparse_expr(child.func)
                if full_expr.startswith("bpy.ops."):
                    op_id = full_expr[len("bpy.ops.") :]
                    if "." in op_id:
                        calls.append(op_id)
                calls.append(child.func.attr)
    return list(dict.fromkeys(calls))


def _extract_blender_class_metadata(node: ast.ClassDef, bases: List[str]) -> Dict[str, object]:
    """Extract Blender-specific RNA class attributes (`bl_idname`, `bl_label`, `bpy.props`, etc.)."""
    is_blender = any(
        b in _BLENDER_BASE_CLASSES or b.endswith(("Operator", "Panel", "Menu", "PropertyGroup", "AddonPreferences", "UIList"))
        for b in bases
    )
    bl_meta: Dict[str, object] = {}
    props: List[str] = []

    for stmt in node.body:
        if isinstance(stmt, ast.Assign):
            for target in stmt.targets:
                if isinstance(target, ast.Name):
                    if target.id.startswith("bl_") and isinstance(stmt.value, ast.Constant):
                        bl_meta[target.id] = stmt.value.value
                        is_blender = True
                    elif isinstance(stmt.value, ast.Call):
                        call_name = _unparse_expr(stmt.value.func).split(".")[-1]
                        if call_name in _BLENDER_PROP_TYPES:
                            props.append(f"{target.id}: {call_name}")
                            is_blender = True
        elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
            for candidate_node in (stmt.annotation, stmt.value):
                if isinstance(candidate_node, ast.Call):
                    call_name = _unparse_expr(candidate_node.func).split(".")[-1]
                    if call_name in _BLENDER_PROP_TYPES:
                        props.append(f"{stmt.target.id}: {call_name}")
                        is_blender = True
                        break

    if not is_blender:
        return {}
    if props:
        bl_meta["blender_props"] = props
    return bl_meta


def _collect_python_symbols(file_path: Path, source: str, rel_root: Path) -> List[dict]:
    """Parse Python & Blender Python AST to extract rich symbol metadata."""
    try:
        tree = ast.parse(source, filename=str(file_path))
    except SyntaxError:
        return []

    rel = str(file_path.relative_to(rel_root)) if file_path.is_relative_to(rel_root) else str(file_path)
    lines = source.splitlines()
    symbols: List[dict] = []

    def visit_nodes(nodes: list, parent_name: str = "") -> None:
        for node in nodes:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                kind = (
                    "method"
                    if parent_name
                    else ("async_function" if isinstance(node, ast.AsyncFunctionDef) else "function")
                )
                qualname = f"{parent_name}.{node.name}" if parent_name else node.name
                sig_line = (
                    lines[node.lineno - 1].strip()
                    if 1 <= node.lineno <= len(lines)
                    else f"def {node.name}(...)"
                )
                doc = ast.get_docstring(node) or ""
                calls = _extract_python_calls(node)
                symbols.append(
                    {
                        "name": node.name,
                        "qualname": qualname,
                        "kind": kind,
                        "language": "python",
                        "file": rel,
                        "line": node.lineno,
                        "end_line": getattr(node, "end_lineno", node.lineno),
                        "character": node.col_offset + 1,
                        "signature": sig_line,
                        "docstring": doc,
                        "bases": [],
                        "calls": calls,
                        "aliases": [],
                        "blender_meta": {},
                    }
                )
                visit_nodes(node.body, parent_name=qualname)
            elif isinstance(node, ast.ClassDef):
                qualname = f"{parent_name}.{node.name}" if parent_name else node.name
                sig_line = (
                    lines[node.lineno - 1].strip()
                    if 1 <= node.lineno <= len(lines)
                    else f"class {node.name}"
                )
                doc = ast.get_docstring(node) or ""
                bases = []
                for b in node.bases:
                    unparsed = _unparse_expr(b)
                    if unparsed:
                        bases.append(unparsed)
                    if isinstance(b, ast.Attribute) and b.attr not in bases:
                        bases.append(b.attr)

                bl_meta = _extract_blender_class_metadata(node, bases)
                aliases: List[str] = []
                kind = "blender_class" if bl_meta else "class"
                bl_idname = bl_meta.get("bl_idname")
                if isinstance(bl_idname, str) and bl_idname:
                    aliases.append(bl_idname)
                    aliases.append(f"bpy.ops.{bl_idname}")

                class_calls: List[str] = []
                for sub in node.body:
                    if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        for c in _extract_python_calls(sub):
                            if c not in class_calls:
                                class_calls.append(c)

                if bl_meta:
                    meta_lines = []
                    for k, v in bl_meta.items():
                        meta_lines.append(f"{k}: {v}")
                    meta_block = "Blender RNA Metadata:\n" + "\n".join(f"  - {m}" for m in meta_lines)
                    doc = f"{doc}\n\n{meta_block}".strip() if doc else meta_block

                symbols.append(
                    {
                        "name": node.name,
                        "qualname": qualname,
                        "kind": kind,
                        "language": "blender_python" if bl_meta else "python",
                        "file": rel,
                        "line": node.lineno,
                        "end_line": getattr(node, "end_lineno", node.lineno),
                        "character": node.col_offset + 1,
                        "signature": sig_line,
                        "docstring": doc,
                        "bases": bases,
                        "calls": class_calls,
                        "aliases": aliases,
                        "blender_meta": bl_meta,
                    }
                )
                visit_nodes(node.body, parent_name=qualname)
            elif isinstance(node, ast.Assign) and not parent_name:
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        sig_line = (
                            lines[node.lineno - 1].strip()
                            if 1 <= node.lineno <= len(lines)
                            else target.id
                        )
                        doc = ""
                        if target.id == "bl_info" and isinstance(node.value, ast.Dict):
                            try:
                                info_val = ast.literal_eval(node.value)
                                if isinstance(info_val, dict):
                                    doc = "Blender Add-on Manifest (`bl_info`):\n" + "\n".join(
                                        f"  - {k}: {v}" for k, v in info_val.items()
                                    )
                            except Exception:
                                pass
                        symbols.append(
                            {
                                "name": target.id,
                                "qualname": target.id,
                                "kind": "variable",
                                "language": "python",
                                "file": rel,
                                "line": node.lineno,
                                "end_line": getattr(node, "end_lineno", node.lineno),
                                "character": target.col_offset + 1,
                                "signature": sig_line,
                                "docstring": doc,
                                "bases": [],
                                "calls": [],
                                "aliases": [],
                                "blender_meta": {},
                            }
                        )

    visit_nodes(tree.body)
    return symbols


def _find_matching_brace_end_line(lines: List[str], start_line_idx: int) -> int:
    """Find 1-based end line of a `{ ... }` block starting at `start_line_idx` (0-based)."""
    depth = 0
    started = False
    for idx in range(start_line_idx, len(lines)):
        line = re.sub(r"//.*$", "", lines[idx])
        for ch in line:
            if ch == "{":
                depth += 1
                started = True
            elif ch == "}":
                depth -= 1
                if started and depth <= 0:
                    return idx + 1
    return start_line_idx + 1


def _extract_leading_comment_doc(lines: List[str], line_idx: int, comment_prefix: str = "//") -> str:
    """Extract contiguous JSDoc `/** ... */` or line comments immediately above `line_idx` (0-based)."""
    if line_idx <= 0:
        return ""
    collected: List[str] = []
    idx = line_idx - 1
    in_block = False
    while idx >= 0:
        stripped = lines[idx].strip()
        if not stripped:
            break
        if in_block:
            collected.append(stripped.lstrip("*").strip())
            if stripped.startswith("/*"):
                break
            idx -= 1
            continue
        if stripped.endswith("*/"):
            if stripped.startswith("/*"):
                collected.append(stripped.strip("/* ").strip())
                break
            in_block = True
            collected.append(stripped.rstrip("*/").lstrip("*").strip())
            idx -= 1
            continue
        if stripped.startswith(comment_prefix) and not stripped.startswith("#!"):
            collected.append(stripped.lstrip(comment_prefix).strip())
            idx -= 1
            continue
        break
    collected.reverse()
    return "\n".join(c for c in collected if c)


def _extract_js_calls(body_text: str, self_name: str) -> List[str]:
    calls: List[str] = []
    for match in re.finditer(r"\b([A-Za-z_$][A-Za-z0-9_$]*)\s*\(", body_text):
        callee = match.group(1)
        if callee != self_name and callee not in _JS_KEYWORDS:
            calls.append(callee)
    return list(dict.fromkeys(calls))


def _collect_javascript_symbols(file_path: Path, source: str, rel_root: Path) -> List[dict]:
    """Extract functions, arrow functions, classes, methods, constants, and call graphs from JS/TS files."""
    rel = str(file_path.relative_to(rel_root)) if file_path.is_relative_to(rel_root) else str(file_path)
    lines = source.splitlines()
    symbols: List[dict] = []

    fn_decl_re = re.compile(
        r"^\s*(?:export\s+)?(?:default\s+)?(async\s+)?function\s*\*?\s*([A-Za-z_$][A-Za-z0-9_$]*)\s*\("
    )
    arrow_or_fn_expr_re = re.compile(
        r"^\s*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*(?::[^=]+)?=\s*(?:(async)\s+)?(?:\([^)]*\)|[A-Za-z_$][A-Za-z0-9_$]*)\s*=>|^\s*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*=\s*(async\s+)?function\b"
    )
    class_re = re.compile(
        r"^\s*(?:export\s+)?(?:default\s+)?(?:abstract\s+)?class\s+([A-Za-z_$][A-Za-z0-9_$]*)(?:\s+extends\s+([A-Za-z0-9_$.]+))?"
    )
    interface_type_re = re.compile(
        r"^\s*(?:export\s+)?(interface|type|enum)\s+([A-Za-z_$][A-Za-z0-9_$]*)"
    )
    const_var_re = re.compile(
        r"^\s*(?:export\s+)?(const|let|var)\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*(?::[^=]+)?="
    )
    method_re = re.compile(
        r"^\s+(?:(?:public|private|protected|static|readonly|override|async|get|set)\s+)*([A-Za-z_$][A-Za-z0-9_$]*)\s*\([^;]*\)\s*(?::[^{]+)?\{"
    )

    active_class: Optional[ Tuple[str, int] ] = None

    for idx, raw_line in enumerate(lines):
        lineno = idx + 1
        if active_class and lineno > active_class[1]:
            active_class = None

        # 1. Class declaration
        m_cls = class_re.match(raw_line)
        if m_cls:
            cls_name = m_cls.group(1)
            base_cls = m_cls.group(2)
            end_line = _find_matching_brace_end_line(lines, idx)
            doc = _extract_leading_comment_doc(lines, idx, "//")
            active_class = (cls_name, end_line)
            symbols.append(
                {
                    "name": cls_name,
                    "qualname": cls_name,
                    "kind": "class",
                    "language": "javascript",
                    "file": rel,
                    "line": lineno,
                    "end_line": end_line,
                    "character": m_cls.start(1) + 1,
                    "signature": raw_line.strip(),
                    "docstring": doc,
                    "bases": [base_cls] if base_cls else [],
                    "calls": [],
                    "aliases": [],
                    "blender_meta": {},
                }
            )
            continue

        # 2. Function declaration
        m_fn = fn_decl_re.match(raw_line)
        if m_fn:
            is_async, fn_name = bool(m_fn.group(1)), m_fn.group(2)
            end_line = _find_matching_brace_end_line(lines, idx)
            body_slice = "\n".join(lines[idx:end_line])
            doc = _extract_leading_comment_doc(lines, idx, "//")
            symbols.append(
                {
                    "name": fn_name,
                    "qualname": fn_name,
                    "kind": "async_function" if is_async else "function",
                    "language": "javascript",
                    "file": rel,
                    "line": lineno,
                    "end_line": end_line,
                    "character": m_fn.start(2) + 1,
                    "signature": raw_line.strip(),
                    "docstring": doc,
                    "bases": [],
                    "calls": _extract_js_calls(body_slice, fn_name),
                    "aliases": [],
                    "blender_meta": {},
                }
            )
            continue

        # 3. Arrow function or function expression
        m_arrow = arrow_or_fn_expr_re.match(raw_line)
        if m_arrow:
            fn_name = m_arrow.group(1) or m_arrow.group(3)
            is_async = bool(m_arrow.group(2) or m_arrow.group(4))
            char_pos = (m_arrow.start(1) if m_arrow.group(1) else m_arrow.start(3)) + 1
            end_line = _find_matching_brace_end_line(lines, idx) if "{" in raw_line else lineno
            body_slice = "\n".join(lines[idx:end_line])
            doc = _extract_leading_comment_doc(lines, idx, "//")
            symbols.append(
                {
                    "name": fn_name,
                    "qualname": fn_name,
                    "kind": "async_function" if is_async else "function",
                    "language": "javascript",
                    "file": rel,
                    "line": lineno,
                    "end_line": end_line,
                    "character": char_pos,
                    "signature": raw_line.strip(),
                    "docstring": doc,
                    "bases": [],
                    "calls": _extract_js_calls(body_slice, fn_name),
                    "aliases": [],
                    "blender_meta": {},
                }
            )
            continue

        # 4. Class method inside an active class
        if active_class:
            m_meth = method_re.match(raw_line)
            if m_meth:
                meth_name = m_meth.group(1)
                if meth_name not in _JS_KEYWORDS:
                    cls_name = active_class[0]
                    end_line = _find_matching_brace_end_line(lines, idx)
                    body_slice = "\n".join(lines[idx:end_line])
                    doc = _extract_leading_comment_doc(lines, idx, "//")
                    symbols.append(
                        {
                            "name": meth_name,
                            "qualname": f"{cls_name}.{meth_name}",
                            "kind": "method",
                            "language": "javascript",
                            "file": rel,
                            "line": lineno,
                            "end_line": end_line,
                            "character": m_meth.start(1) + 1,
                            "signature": raw_line.strip(),
                            "docstring": doc,
                            "bases": [],
                            "calls": _extract_js_calls(body_slice, meth_name),
                            "aliases": [],
                            "blender_meta": {},
                        }
                    )
                    continue

        # 5. Interface / Type / Enum
        m_it = interface_type_re.match(raw_line)
        if m_it:
            kind_kw, name = m_it.group(1), m_it.group(2)
            end_line = _find_matching_brace_end_line(lines, idx) if "{" in raw_line else lineno
            doc = _extract_leading_comment_doc(lines, idx, "//")
            symbols.append(
                {
                    "name": name,
                    "qualname": name,
                    "kind": kind_kw,
                    "language": "javascript",
                    "file": rel,
                    "line": lineno,
                    "end_line": end_line,
                    "character": m_it.start(2) + 1,
                    "signature": raw_line.strip(),
                    "docstring": doc,
                    "bases": [],
                    "calls": [],
                    "aliases": [],
                    "blender_meta": {},
                }
            )
            continue

        # 6. Top-level variable / constant
        if not active_class:
            m_var = const_var_re.match(raw_line)
            if m_var:
                name = m_var.group(2)
                doc = _extract_leading_comment_doc(lines, idx, "//")
                symbols.append(
                    {
                        "name": name,
                        "qualname": name,
                        "kind": "variable",
                        "language": "javascript",
                        "file": rel,
                        "line": lineno,
                        "end_line": lineno,
                        "character": m_var.start(2) + 1,
                        "signature": raw_line.strip(),
                        "docstring": doc,
                        "bases": [],
                        "calls": [],
                        "aliases": [],
                        "blender_meta": {},
                    }
                )

    return symbols


def _extract_shell_calls(body_lines: List[str], self_name: str) -> List[str]:
    calls: List[str] = []
    for raw in body_lines:
        clean = re.sub(r"#.*$", "", raw).strip()
        if not clean:
            continue
        segments = re.split(r"[|;&]+|\$\(", clean)
        for seg in segments:
            seg = seg.strip().lstrip("({!")
            m = re.match(r"^([A-Za-z_][A-Za-z0-9_-]*)", seg)
            if m:
                cmd = m.group(1)
                if cmd != self_name and cmd not in _SHELL_KEYWORDS:
                    calls.append(cmd)
    return list(dict.fromkeys(calls))


def _collect_shell_symbols(file_path: Path, source: str, rel_root: Path) -> List[dict]:
    """Extract shell functions, exported/top-level variables, doc comments, and call graphs from bash/sh/zsh."""
    rel = str(file_path.relative_to(rel_root)) if file_path.is_relative_to(rel_root) else str(file_path)
    lines = source.splitlines()
    symbols: List[dict] = []

    fn_re = re.compile(
        r"^\s*(?:function\s+([A-Za-z_][A-Za-z0-9_-]*)\s*(?:\(\s*\))?\s*\{?|([A-Za-z_][A-Za-z0-9_-]*)\s*\(\s*\)\s*\{?)"
    )
    var_re = re.compile(
        r"^\s*(?:(export|readonly|declare\s+-[a-zA-Z]+)\s+)?([A-Za-z_][A-Za-z0-9_]*)=([^=\s].*)?$"
    )

    in_fn_until = 0
    for idx, raw_line in enumerate(lines):
        lineno = idx + 1
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue

        m_fn = fn_re.match(raw_line)
        if m_fn:
            fn_name = m_fn.group(1) or m_fn.group(2)
            if fn_name and fn_name not in _SHELL_KEYWORDS:
                char_pos = (m_fn.start(1) if m_fn.group(1) else m_fn.start(2)) + 1
                end_line = _find_matching_brace_end_line(lines, idx)
                in_fn_until = max(in_fn_until, end_line)
                doc = _extract_leading_comment_doc(lines, idx, "#")
                body_lines = lines[idx + 1 : max(idx + 1, end_line - 1)]
                symbols.append(
                    {
                        "name": fn_name,
                        "qualname": fn_name,
                        "kind": "function",
                        "language": "shell",
                        "file": rel,
                        "line": lineno,
                        "end_line": end_line,
                        "character": char_pos,
                        "signature": raw_line.strip(),
                        "docstring": doc,
                        "bases": [],
                        "calls": _extract_shell_calls(body_lines, fn_name),
                        "aliases": [],
                        "blender_meta": {},
                    }
                )
                continue

        if lineno > in_fn_until:
            m_var = var_re.match(raw_line)
            if m_var:
                var_name = m_var.group(2)
                doc = _extract_leading_comment_doc(lines, idx, "#")
                symbols.append(
                    {
                        "name": var_name,
                        "qualname": var_name,
                        "kind": "variable",
                        "language": "shell",
                        "file": rel,
                        "line": lineno,
                        "end_line": lineno,
                        "character": m_var.start(2) + 1,
                        "signature": raw_line.strip(),
                        "docstring": doc,
                        "bases": [],
                        "calls": [],
                        "aliases": [],
                        "blender_meta": {},
                    }
                )

    return symbols


def _collect_generic_symbols(file_path: Path, source: str, rel_root: Path) -> List[dict]:
    """Extract symbols from other languages (Go/Rust/C++) via regex."""
    rel = str(file_path.relative_to(rel_root)) if file_path.is_relative_to(rel_root) else str(file_path)
    symbols: List[dict] = []
    pattern = re.compile(
        r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?"
        r"(function|class|interface|type|const|let|fn|func|struct|enum)\s+([A-Za-z_][A-Za-z0-9_]*)"
    )
    for idx, raw_line in enumerate(source.splitlines(), start=1):
        m = pattern.match(raw_line)
        if m:
            kind_kw, name = m.group(1), m.group(2)
            symbols.append(
                {
                    "name": name,
                    "qualname": name,
                    "kind": kind_kw,
                    "language": "generic",
                    "file": rel,
                    "line": idx,
                    "end_line": idx,
                    "character": m.start(2) + 1,
                    "signature": raw_line.strip(),
                    "docstring": "",
                    "bases": [],
                    "calls": [],
                    "aliases": [],
                    "blender_meta": {},
                }
            )
    return symbols


def _symbols_for_file(file_path: Path, rel_root: Path) -> List[dict]:
    try:
        source = file_path.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return []
    suffix = file_path.suffix.lower()
    if suffix in {".py", ".pyi"}:
        return _collect_python_symbols(file_path, source, rel_root)
    if suffix in _JS_EXTENSIONS:
        return _collect_javascript_symbols(file_path, source, rel_root)
    if _is_shell_file(file_path, source):
        return _collect_shell_symbols(file_path, source, rel_root)
    return _collect_generic_symbols(file_path, source, rel_root)


def _symbol_matches(sym: dict, target: str) -> bool:
    if sym["name"] == target or sym["qualname"] == target:
        return True
    aliases = sym.get("aliases", [])
    return target in aliases


def _collect_diagnostics(file_path: Path, source: str, rel_root: Path) -> List[str]:
    """Run syntax and semantic lint checks for Python, Blender Python, JS/TS, and Shell files."""
    rel = str(file_path.relative_to(rel_root)) if file_path.is_relative_to(rel_root) else str(file_path)
    suffix = file_path.suffix.lower()
    issues: List[str] = []

    if suffix in {".py", ".pyi"}:
        try:
            tree = ast.parse(source, filename=str(file_path))
            # Check Blender classes for required RNA attributes
            for node in ast.walk(tree):
                if isinstance(node, ast.ClassDef):
                    bases = [_unparse_expr(b) for b in node.bases]
                    is_op = any(b in {"Operator", "bpy.types.Operator"} for b in bases)
                    is_panel = any(b in {"Panel", "bpy.types.Panel"} for b in bases)
                    assigned_names: Set[str] = set()
                    for stmt in node.body:
                        if isinstance(stmt, ast.Assign):
                            for t in stmt.targets:
                                if isinstance(t, ast.Name):
                                    assigned_names.add(t.id)
                    if is_op and "bl_idname" not in assigned_names:
                        issues.append(
                            f"- `{rel}:{node.lineno}` [Blender Warning] Operator class `{node.name}` is missing `bl_idname`."
                        )
                    if (is_op or is_panel) and "bl_label" not in assigned_names:
                        issues.append(
                            f"- `{rel}:{node.lineno}` [Blender Warning] Blender class `{node.name}` is missing `bl_label`."
                        )
        except SyntaxError as exc:
            issues.append(
                f"- `{rel}:{exc.lineno or 1}:{exc.offset or 1}` [SyntaxError] {exc.msg}"
            )
        return issues

    if _is_shell_file(file_path, source):
        bash_bin = shutil.which("bash")
        if bash_bin:
            proc = subprocess.run(
                [bash_bin, "-n", str(file_path)],
                capture_output=True,
                text=True,
                timeout=5,
            )
            if proc.returncode != 0:
                for err_line in proc.stderr.strip().splitlines():
                    issues.append(f"- `{rel}` [Shell SyntaxError] {err_line.strip()}")
        return issues

    if suffix in {".js", ".mjs", ".cjs"}:
        node_bin = shutil.which("node")
        if node_bin:
            proc = subprocess.run(
                [node_bin, "--check", str(file_path)],
                capture_output=True,
                text=True,
                timeout=5,
            )
            if proc.returncode != 0:
                first_err = " | ".join(l.strip() for l in proc.stderr.splitlines()[:3] if l.strip())
                issues.append(f"- `{rel}` [JS SyntaxError] {first_err}")
        return issues

    return issues


@register_tool()
def lsp(
    operation: str,
    file_path: str,
    line: int = 1,
    character: int = 1,
    query: Optional[str] = None,
    confirm_func: Optional[Callable] = None,
) -> str:
    """Perform code intelligence queries (goToDefinition, findReferences, hover, documentSymbol, workspaceSymbol, goToImplementation, prepareCallHierarchy, incomingCalls, outgoingCalls, diagnostics) across Python, Blender Python, JavaScript/TypeScript, and Shell."""
    if operation not in VALID_OPERATIONS:
        err = f"Error: Unsupported LSP `operation` '{operation}'. Must be one of: {sorted(VALID_OPERATIONS)}"
        audit_log("lsp", {"operation": operation, "file_path": file_path}, "error", err)
        return err

    if not isinstance(line, int) or line < 1:
        return "Error: `line` must be a 1-based positive integer."
    if not isinstance(character, int) or character < 1:
        return "Error: `character` must be a 1-based positive integer."

    try:
        resolved = resolve_and_verify_path(file_path, confirm_func)
    except Exception as exc:
        err = f"Error resolving file_path '{file_path}': {exc}"
        audit_log("lsp", {"operation": operation, "file_path": file_path}, "error", err)
        return err

    if not resolved.exists() or not resolved.is_file():
        err = f"Error: File '{file_path}' does not exist."
        audit_log("lsp", {"operation": operation, "file_path": file_path}, "error", err)
        return err

    workspace_root = Path.cwd().resolve()
    source_text = resolved.read_text(encoding="utf-8", errors="replace")

    # 0. diagnostics
    if operation == "diagnostics":
        diags = _collect_diagnostics(resolved, source_text, workspace_root)
        audit_log("lsp", {"operation": operation, "file_path": file_path, "count": len(diags)}, "success")
        if not diags:
            return f"No diagnostics or syntax errors found in `{file_path}`."
        return f"### Diagnostics in `{file_path}` ({len(diags)}):\n" + "\n".join(diags)

    # 1. documentSymbol
    if operation == "documentSymbol":
        syms = _symbols_for_file(resolved, workspace_root)
        audit_log("lsp", {"operation": operation, "file_path": file_path, "count": len(syms)}, "success")
        if not syms:
            return f"No symbols found in `{file_path}`."
        out = [f"### Document Symbols in `{file_path}` ({len(syms)}):"]
        for s in syms:
            alias_note = f" [bl_idname: `{s['aliases'][0]}`]" if s.get("aliases") else ""
            out.append(
                f"- `{s['qualname']}` ({s['kind']}){alias_note} at line {s['line']}:{s['character']} — `{s['signature']}`"
            )
        return "\n".join(out)

    # Determine target symbol name
    symbol = (query or "").strip() or _extract_symbol_at_position(source_text, line, character)
    if symbol.startswith("bpy.ops."):
        symbol_op = symbol[len("bpy.ops.") :]
    else:
        symbol_op = symbol

    # 2. workspaceSymbol
    if operation == "workspaceSymbol":
        search_term = symbol.lower()
        matches: List[dict] = []
        for wf in _iter_workspace_files(workspace_root):
            for s in _symbols_for_file(wf, workspace_root):
                aliases_low = [a.lower() for a in s.get("aliases", [])]
                if (
                    not search_term
                    or search_term in s["name"].lower()
                    or search_term in s["qualname"].lower()
                    or any(search_term in a for a in aliases_low)
                ):
                    matches.append(s)
        audit_log("lsp", {"operation": operation, "symbol": symbol, "count": len(matches)}, "success")
        if not matches:
            return f"No workspace symbols matching '{symbol}'."
        out = [f"### Workspace Symbols matching `{symbol}` ({len(matches[:50])} shown):"]
        for s in matches[:50]:
            alias_note = f" [bl_idname: `{s['aliases'][0]}`]" if s.get("aliases") else ""
            out.append(f"- `{s['qualname']}` ({s['kind']}){alias_note} — `{s['file']}:{s['line']}:{s['character']}`")
        return "\n".join(out)

    if not symbol:
        err = f"No symbol identifier found at `{file_path}:{line}:{character}`."
        audit_log("lsp", {"operation": operation, "file_path": file_path}, "error", err)
        return err

    # Gather symbols across current file first, then workspace
    local_syms = _symbols_for_file(resolved, workspace_root)
    all_syms: List[dict] = list(local_syms)
    for wf in _iter_workspace_files(workspace_root):
        if wf.resolve() != resolved.resolve():
            all_syms.extend(_symbols_for_file(wf, workspace_root))

    # 3. goToDefinition
    if operation == "goToDefinition":
        defs = [s for s in all_syms if _symbol_matches(s, symbol) or _symbol_matches(s, symbol_op)]
        audit_log("lsp", {"operation": operation, "symbol": symbol, "count": len(defs)}, "success")
        if not defs:
            return f"No definition found for symbol `{symbol}`."
        out = [f"### Definitions for `{symbol}`:"]
        for d in defs[:20]:
            out.append(f"- `{d['file']}:{d['line']}:{d['character']}` ({d['kind']}) — `{d['signature']}`")
        return "\n".join(out)

    # 4. hover
    if operation == "hover":
        defs = [s for s in all_syms if _symbol_matches(s, symbol) or _symbol_matches(s, symbol_op)]
        if not defs and symbol in _BLENDER_BUILTIN_DOCS:
            bdoc = _BLENDER_BUILTIN_DOCS[symbol]
            audit_log("lsp", {"operation": operation, "symbol": symbol, "found": True}, "success")
            return (
                f"### Hover: `{bdoc['qualname']}` ({bdoc['kind']})\n"
                f"- **Signature**: `{bdoc['signature']}`\n\n"
                f"**Documentation**:\n{bdoc['docstring']}"
            )
        audit_log("lsp", {"operation": operation, "symbol": symbol, "found": bool(defs)}, "success")
        if not defs:
            return f"No hover information available for `{symbol}`."
        primary = defs[0]
        lines_out = [
            f"### Hover: `{primary['qualname']}` ({primary['kind']})",
            f"- **Location**: `{primary['file']}:{primary['line']}:{primary['character']}`",
            f"- **Signature**: `{primary['signature']}`",
        ]
        if primary.get("docstring"):
            lines_out.append(f"\n**Documentation**:\n{primary['docstring']}")
        return "\n".join(lines_out)

    # 5. findReferences
    if operation == "findReferences":
        patterns = [rf"\b{re.escape(symbol)}\b"]
        for s in all_syms:
            if _symbol_matches(s, symbol) or _symbol_matches(s, symbol_op):
                patterns.append(rf"\b{re.escape(s['name'])}\b")
                for alias in s.get("aliases", []):
                    patterns.append(re.escape(alias))
        combined_re = re.compile("|".join(dict.fromkeys(patterns)))
        refs: List[str] = []
        candidate_files = [resolved] + [
            wf for wf in _iter_workspace_files(workspace_root) if wf.resolve() != resolved.resolve()
        ]
        for wf in candidate_files:
            try:
                text = wf.read_text(encoding="utf-8", errors="replace")
            except Exception:
                continue
            rel = str(wf.relative_to(workspace_root)) if wf.is_relative_to(workspace_root) else str(wf)
            for lno, raw_line in enumerate(text.splitlines(), start=1):
                m = combined_re.search(raw_line)
                if m:
                    refs.append(f"- `{rel}:{lno}:{m.start() + 1}` — `{raw_line.strip()[:100]}`")
                    if len(refs) >= 60:
                        break
            if len(refs) >= 60:
                break
        audit_log("lsp", {"operation": operation, "symbol": symbol, "count": len(refs)}, "success")
        if not refs:
            return f"No references found for `{symbol}`."
        return f"### References to `{symbol}` ({len(refs)} shown):\n" + "\n".join(refs)

    # 6. goToImplementation
    if operation == "goToImplementation":
        impls: List[dict] = []
        for s in all_syms:
            if (
                symbol in s.get("bases", [])
                or _symbol_matches(s, symbol)
                or _symbol_matches(s, symbol_op)
                and s["kind"] in {"method", "function", "async_function", "class", "blender_class"}
            ):
                impls.append(s)
        audit_log("lsp", {"operation": operation, "symbol": symbol, "count": len(impls)}, "success")
        if not impls:
            return f"No implementations found for `{symbol}`."
        out = [f"### Implementations of `{symbol}` ({len(impls)}):"]
        for imp in impls[:30]:
            out.append(
                f"- `{imp['qualname']}` ({imp['kind']}) at `{imp['file']}:{imp['line']}:{imp['character']}` — `{imp['signature']}`"
            )
        return "\n".join(out)

    # 7. prepareCallHierarchy
    if operation == "prepareCallHierarchy":
        callable_syms = [
            s
            for s in all_syms
            if (_symbol_matches(s, symbol) or _symbol_matches(s, symbol_op))
            and s["kind"] in {"function", "async_function", "method", "blender_class"}
        ]
        audit_log("lsp", {"operation": operation, "symbol": symbol, "count": len(callable_syms)}, "success")
        if not callable_syms:
            return f"No callable function or method `{symbol}` found for call hierarchy."
        out = [f"### Call Hierarchy Item for `{symbol}`:"]
        for c in callable_syms[:10]:
            out.append(
                f"- `{c['qualname']}` ({c['kind']}) at `{c['file']}:{c['line']}:{c['character']}` "
                f"(calls {len(c.get('calls', []))} symbols)"
            )
        return "\n".join(out)

    # 8. incomingCalls
    if operation == "incomingCalls":
        target_names: Set[str] = {symbol, symbol_op}
        for s in all_syms:
            if _symbol_matches(s, symbol) or _symbol_matches(s, symbol_op):
                target_names.add(s["name"])
                for alias in s.get("aliases", []):
                    target_names.add(alias)

        callers = [
            s
            for s in all_syms
            if any(t in s.get("calls", []) for t in target_names)
        ]
        audit_log("lsp", {"operation": operation, "symbol": symbol, "count": len(callers)}, "success")
        if not callers:
            return f"No incoming calls found for `{symbol}`."
        out = [f"### Incoming Calls to `{symbol}` ({len(callers)}):"]
        for c in callers[:30]:
            out.append(f"- `{c['qualname']}` at `{c['file']}:{c['line']}:{c['character']}`")
        return "\n".join(out)

    # 9. outgoingCalls
    target_callables = [
        s
        for s in local_syms
        if (_symbol_matches(s, symbol) or _symbol_matches(s, symbol_op))
        and s["kind"] in {"function", "async_function", "method", "blender_class"}
    ]
    if not target_callables:
        enclosing = [
            s
            for s in local_syms
            if s["line"] <= line <= s.get("end_line", s["line"])
        ]
        enclosing.sort(key=lambda s: (s["kind"] in {"class", "blender_class"}, s.get("end_line", s["line"]) - s["line"]))
        target_callables = enclosing
    if not target_callables:
        target_callables = [
            s for s in all_syms if _symbol_matches(s, symbol) or _symbol_matches(s, symbol_op)
        ]

    if not target_callables:
        return f"No enclosing callable found for `{symbol}`."

    chosen = target_callables[0]
    called_names = chosen.get("calls", [])
    audit_log("lsp", {"operation": operation, "symbol": chosen["name"], "count": len(called_names)}, "success")
    if not called_names:
        return f"No outgoing calls found inside `{chosen['qualname']}`."

    out = [f"### Outgoing Calls from `{chosen['qualname']}` ({len(called_names)}):"]
    for callee in called_names[:40]:
        callee_def = next(
            (s for s in all_syms if _symbol_matches(s, callee)),
            None,
        )
        if callee_def:
            out.append(
                f"- `{callee}` -> `{callee_def['file']}:{callee_def['line']}:{callee_def['character']}`"
            )
        else:
            out.append(f"- `{callee}` (external/built-in)")
    return "\n".join(out)

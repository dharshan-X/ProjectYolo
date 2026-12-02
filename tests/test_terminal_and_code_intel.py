import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tools.base import (
    authorize_directory,
    get_authorized_directories,
    is_path_authorized,
    resolve_and_verify_path,
    revoke_directory,
)
from tools.code_intel import (
    analyze_call_graph,
    dependency_graph,
    detect_affected_tests,
    refactor_code,
    trace_execution,
)
from tools.codebase_ops import codebase_index, codebase_search
from tools.file_ops import delete_file, edit_file, write_file
from tools.lsp_ops import lsp
from tools.system_ops import run_bash
from tools.terminal_control import (
    SHELL_STATE,
    detect_interactive_prompt,
    process_manage,
    terminal_env,
    terminal_history,
)


# ─────────────────────────────────────────────────────────────────────────────
# Section 2: Persistent, unrestricted terminal control
# ─────────────────────────────────────────────────────────────────────────────


def test_authorized_user_directories_music_and_downloads():
    auth_dirs = get_authorized_directories()
    home = Path.home().resolve()
    assert (home / "Music").resolve() in auth_dirs
    assert (home / "Downloads").resolve() in auth_dirs

    # Verify tilde paths inside ~/Music and ~/Downloads resolve without confirmation prompts
    music_target = resolve_and_verify_path("~/Music/test_track_metadata.json")
    downloads_target = resolve_and_verify_path("~/Downloads/archive_manifest.txt")
    assert music_target == (home / "Music" / "test_track_metadata.json").resolve()
    assert downloads_target == (home / "Downloads" / "archive_manifest.txt").resolve()
    assert is_path_authorized(music_target)
    assert is_path_authorized(downloads_target)


def test_runtime_authorize_and_revoke_directory(tmp_path):
    external_dir = tmp_path / "external_project"
    external_dir.mkdir()
    target_file = external_dir / "notes.txt"

    try:
        authorize_directory(str(external_dir))
        resolved = resolve_and_verify_path(str(target_file))
        assert resolved == target_file.resolve()
    finally:
        revoke_directory(str(external_dir))


def test_persistent_working_directory_and_env_across_commands(tmp_path):
    orig_cwd = Path.cwd()
    SHELL_STATE.reset(cwd=tmp_path)
    sub_dir = tmp_path / "nested_workspace"
    sub_dir.mkdir()

    try:
        # 1. `cd` in one command persists to the next command
        out1 = run_bash(f"cd '{sub_dir}' && pwd")
        assert str(sub_dir.resolve()) in out1

        out2 = run_bash("pwd")
        assert str(sub_dir.resolve()) in out2
        assert Path(SHELL_STATE.get_cwd()).resolve() == sub_dir.resolve()

        # 2. Environment variables set in a shell command persist to subsequent commands
        run_bash("export PERSISTENT_TOKEN='alpha_99'\nSECOND_VAR='bravo_42'")
        out3 = run_bash("echo \"${PERSISTENT_TOKEN}:${SECOND_VAR}\"")
        assert "alpha_99:bravo_42" in out3

        # 3. `terminal_env` tool can inspect, set, and unset persistent variables
        set_res = terminal_env(action="set", name="CUSTOM_FLAG", value="enabled")
        assert "CUSTOM_FLAG" in set_res
        get_res = terminal_env(action="get", name="CUSTOM_FLAG")
        assert "enabled" in get_res
        out4 = run_bash("echo $CUSTOM_FLAG")
        assert "enabled" in out4

        terminal_env(action="unset", name="CUSTOM_FLAG")
        assert SHELL_STATE.get_env("CUSTOM_FLAG") is None
    finally:
        os.chdir(orig_cwd)
        SHELL_STATE.reset(cwd=orig_cwd)


def test_shell_history_and_command_replay(tmp_path):
    orig_cwd = Path.cwd()
    SHELL_STATE.reset(cwd=tmp_path)
    terminal_history(action="clear")
    marker = tmp_path / "replayed.txt"

    try:
        run_bash(f"echo 'run_once' >> '{marker}'")
        hist_list = terminal_history(action="list", limit=5)
        assert "run_once" in hist_list

        search_out = terminal_history(action="search", pattern="run_once")
        assert "run_once" in search_out

        # Replay most recent command (command_id=0)
        replay_out = terminal_history(action="replay", command_id=0)
        assert "[Replaying #" in replay_out
        lines = marker.read_text(encoding="utf-8").strip().splitlines()
        assert lines == ["run_once", "run_once"]
    finally:
        os.chdir(orig_cwd)
        SHELL_STATE.reset(cwd=orig_cwd)


def test_interactive_prompt_detection():
    pw_info = detect_interactive_prompt("[sudo] password for user: ")
    assert pw_info is not None
    assert "password prompt" in pw_info

    yn_info = detect_interactive_prompt("Do you want to continue? [Y/n] ")
    assert yn_info is not None
    assert "confirmation prompt" in yn_info

    repl_info = detect_interactive_prompt("Python 3.14\n>>> ")
    assert repl_info is not None
    assert "REPL/debugger prompt" in repl_info

    assert detect_interactive_prompt("Build completed successfully in 1.2s\n") is None


def test_process_inspection_and_tree_termination():
    # Spawn a long-running background process with a child process
    proc = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import subprocess, sys, time; "
            "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); "
            "time.sleep(60)",
        ]
    )
    try:
        time.sleep(0.25)
        inspect_out = process_manage(action="inspect", pid=proc.pid)
        assert f"Process Inspection: PID {proc.pid}" in inspect_out

        list_out = process_manage(action="list", name_filter="time.sleep(60)")
        assert str(proc.pid) in list_out

        term_out = process_manage(
            action="terminate", pid=proc.pid, include_children=True, wait_seconds=1.5
        )
        assert str(proc.pid) in term_out
        proc.wait(timeout=3)
    finally:
        if proc.poll() is None:
            proc.kill()


# ─────────────────────────────────────────────────────────────────────────────
# Section 3: Stronger codebase intelligence
# ─────────────────────────────────────────────────────────────────────────────


def test_continuously_updated_semantic_index(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    write_file(
        "billing_engine.py",
        "def calculate_recurring_invoice_discount(subtotal: float, loyalty_tier: int) -> float:\n"
        '    """Compute recurring subscription invoice discounts for enterprise loyalty tiers."""\n'
        "    return subtotal * (0.05 * loyalty_tier)\n",
    )

    # Search immediately finds the newly written file without requiring an explicit codebase_index() call
    res1 = codebase_search("recurring subscription invoice discount loyalty", limit=3)
    assert "billing_engine.py" in res1
    assert "calculate_recurring_invoice_discount" in res1

    # Edit the file with new semantics and verify index updates automatically
    edit_file(
        "billing_engine.py",
        "def calculate_recurring_invoice_discount",
        "def compute_vat_withholding_tax_adjustment(\n    amount: float\n) -> float:\n    return amount * 0.18\n\ndef calculate_recurring_invoice_discount",
    )
    res2 = codebase_search("vat withholding tax adjustment", limit=3)
    assert "billing_engine.py" in res2
    assert "compute_vat_withholding_tax_adjustment" in res2

    # Delete the file and verify it is pruned from the index
    delete_file("billing_engine.py")
    res3 = codebase_search("vat withholding tax adjustment", limit=3)
    assert "No relevant code found" in res3

    # Verify explicit codebase_index() also succeeds offline
    write_file("module_a.py", "def healthcheck_ping():\n    return 'ok'\n")
    idx_out = codebase_index()
    assert "Codebase indexed successfully" in idx_out


def test_lsp_blender_python_javascript_and_shell(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    # 1. Blender Python addon file
    blender_code = (
        "import bpy\n\n"
        "bl_info = {'name': 'Mesh Bevel Helper', 'blender': (4, 0, 0), 'category': 'Mesh'}\n\n"
        "class MESH_OT_quick_bevel(bpy.types.Operator):\n"
        '    """Apply a procedural bevel modifier to the active mesh."""\n'
        "    bl_idname = 'mesh.quick_bevel'\n"
        "    bl_label = 'Quick Bevel Operator'\n"
        "    segments: bpy.props.IntProperty(name='Segments', default=4)\n\n"
        "    def execute(self, context):\n"
        "        helper_prepare_mesh(context)\n"
        "        return {'FINISHED'}\n\n"
        "def helper_prepare_mesh(ctx):\n"
        "    return ctx\n\n"
        "def invoke_bevel_workflow():\n"
        "    bpy.ops.mesh.quick_bevel()\n"
    )
    write_file("blender_addon.py", blender_code)

    doc_syms = lsp("documentSymbol", "blender_addon.py")
    assert "MESH_OT_quick_bevel" in doc_syms
    assert "bl_idname: `mesh.quick_bevel`" in doc_syms

    # Go to definition & hover using Blender's `bl_idname` directly
    goto_op = lsp("goToDefinition", "blender_addon.py", query="mesh.quick_bevel")
    assert "blender_addon.py:5" in goto_op
    assert "blender_class" in goto_op

    hover_op = lsp("hover", "blender_addon.py", query="mesh.quick_bevel")
    assert "Quick Bevel Operator" in hover_op
    assert "segments: IntProperty" in hover_op

    # Built-in bpy hover
    hover_builtin = lsp("hover", "blender_addon.py", query="bpy.context")
    assert "active_object" in hover_builtin

    # Incoming calls to `mesh.quick_bevel` finds `invoke_bevel_workflow` calling `bpy.ops.mesh.quick_bevel()`
    incoming_op = lsp("incomingCalls", "blender_addon.py", query="MESH_OT_quick_bevel")
    assert "invoke_bevel_workflow" in incoming_op

    # 2. JavaScript file
    js_code = (
        "// Formats currency values for display\n"
        "export const formatCurrency = (amount) => {\n"
        "  return normalizeNumber(amount);\n"
        "};\n\n"
        "export function normalizeNumber(val) {\n"
        "  return Number(val).toFixed(2);\n"
        "}\n"
    )
    write_file("ui_helpers.js", js_code)

    js_syms = lsp("documentSymbol", "ui_helpers.js")
    assert "formatCurrency" in js_syms
    assert "normalizeNumber" in js_syms

    js_hover = lsp("hover", "ui_helpers.js", query="formatCurrency")
    assert "Formats currency values for display" in js_hover

    js_outgoing = lsp("outgoingCalls", "ui_helpers.js", query="formatCurrency")
    assert "normalizeNumber" in js_outgoing

    # 3. Shell script
    sh_code = (
        "#!/usr/bin/env bash\n"
        "export DEPLOY_ENV='staging'\n\n"
        "# Verify target cluster connectivity\n"
        "check_cluster() {\n"
        "  log_msg 'checking cluster'\n"
        "}\n\n"
        "log_msg() {\n"
        "  echo \"$1\"\n"
        "}\n"
    )
    write_file("deploy.sh", sh_code)

    sh_syms = lsp("documentSymbol", "deploy.sh")
    assert "DEPLOY_ENV" in sh_syms
    assert "check_cluster" in sh_syms
    assert "log_msg" in sh_syms

    sh_hover = lsp("hover", "deploy.sh", query="check_cluster")
    assert "Verify target cluster connectivity" in sh_hover

    sh_incoming = lsp("incomingCalls", "deploy.sh", query="log_msg")
    assert "check_cluster" in sh_incoming

    sh_diag = lsp("diagnostics", "deploy.sh")
    assert "No diagnostics or syntax errors" in sh_diag


def test_cross_file_dependency_mapping_and_affected_tests(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    write_file(
        "core_math.py",
        "def scale_vector(x: float, factor: float) -> float:\n"
        "    return x * factor\n",
    )
    write_file(
        "physics_service.py",
        "from core_math import scale_vector\n\n"
        "def compute_impulse(mass: float, velocity: float) -> float:\n"
        "    return scale_vector(mass, velocity)\n",
    )
    write_file(
        "tests/test_physics.py",
        "from physics_service import compute_impulse\n\n"
        "def test_impulse_calculation():\n"
        "    assert compute_impulse(2.0, 5.0) == 10.0\n",
    )

    # 1. Dependency map shows direct and transitive reverse dependents
    dep_out = dependency_graph(".", target_file="core_math.py")
    assert "physics_service.py" in dep_out
    assert "tests/test_physics.py" in dep_out

    # 2. Automatic affected test detection finds `tests/test_physics.py` when `core_math.py` changes
    affected_out = detect_affected_tests(
        changed_files=["core_math.py"], symbol="compute_impulse", run_tests=True
    )
    assert "tests/test_physics.py" in affected_out
    assert "test_impulse_calculation" in affected_out
    assert "PASSED" in affected_out


def test_call_graph_and_data_flow_analysis(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    write_file(
        "pipeline.py",
        "import subprocess\n\n"
        "def sanitize_token(raw: str) -> str:\n"
        "    return raw.strip()\n\n"
        "def process_request(user_input: str, multiplier: int) -> str:\n"
        "    cleaned = sanitize_token(user_input)\n"
        "    dead_var = 12345\n"
        "    result = cleaned * multiplier\n"
        "    subprocess.run(cleaned, shell=True)\n"
        "    return result\n",
    )

    analysis = analyze_call_graph("pipeline.py", symbol="process_request", mode="both", depth=2)
    assert "sanitize_token" in analysis
    assert "Return" in analysis
    assert "`user_input`" in analysis
    assert "`multiplier`" in analysis
    assert "dead_var" in analysis
    assert "Sensitive Sink Flow" in analysis


def test_runtime_tracing_tied_to_source_lines(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    write_file(
        "calculator.py",
        "def accumulate(items):\n"
        "    total = 0\n"
        "    for item in items:\n"
        "        total += item * 2\n"
        "    return total\n",
    )

    trace_out = trace_execution("calculator.py", entry_expr="accumulate([3, 5])")
    assert "Return Value**: `16`" in trace_out
    assert "CALL      calculator.py:1 in `accumulate" in trace_out
    assert "calculator.py:4" in trace_out
    assert "total=6" in trace_out
    assert "total=16" in trace_out
    assert "RETURN    calculator.py:5 (`accumulate`) -> 16" in trace_out


def test_safer_automated_refactoring_with_rollback(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    write_file(
        "order_processor.py",
        "def compute_total(unit_price: float, quantity: int) -> float:\n"
        "    # compute_total comment should not be mangled\n"
        "    gross = unit_price * quantity\n"
        "    tax = gross * 0.1\n"
        "    final_amount = gross + tax\n"
        "    return final_amount\n",
    )
    write_file(
        "checkout.py",
        "from order_processor import compute_total\n\n"
        "def run_checkout():\n"
        "    return compute_total(20.0, 3)\n",
    )

    # 1. Token-aware rename across workspace
    rename_res = refactor_code(
        action="rename_symbol",
        file_path=".",
        symbol="compute_total",
        new_name="calculate_order_total",
    )
    assert "Refactoring Completed" in rename_res
    assert "def calculate_order_total(" in Path("order_processor.py").read_text(encoding="utf-8")
    assert "return calculate_order_total(20.0, 3)" in Path("checkout.py").read_text(encoding="utf-8")
    # Comment text stays intact because Python tokenizer only rewrites NAME tokens
    assert "# compute_total comment" in Path("order_processor.py").read_text(encoding="utf-8")

    # 2. Automatic rollback when an edit introduces a syntax error
    bad_res = refactor_code(
        action="batch_edit",
        edits=[
            {
                "file_path": "checkout.py",
                "old_text": "return calculate_order_total(20.0, 3)",
                "new_text": "return calculate_order_total(20.0, 3",
            }
        ],
    )
    assert "automatically rolled back" in bad_res
    # File remains valid and uncorrupted
    assert "return calculate_order_total(20.0, 3)" in Path("checkout.py").read_text(encoding="utf-8")

    # 3. Extract function refactoring
    extract_res = refactor_code(
        action="extract_function",
        file_path="order_processor.py",
        new_name="_compute_final_with_tax",
        start_line=4,
        end_line=5,
    )
    assert "Refactoring Completed" in extract_res
    updated_order_code = Path("order_processor.py").read_text(encoding="utf-8")
    assert "def _compute_final_with_tax(gross):" in updated_order_code
    assert "final_amount = _compute_final_with_tax(gross)" in updated_order_code

    # 4. Rollback extract_function and rename_symbol checkpoints
    rb1 = refactor_code(action="rollback")
    assert "Successfully rolled back" in rb1
    assert "def _compute_final_with_tax" not in Path("order_processor.py").read_text(encoding="utf-8")

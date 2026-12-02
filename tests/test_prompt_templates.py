"""Validate the shipped prompt/loader contract without calling external tools."""

import ast
import json
import os
import re
from pathlib import Path

import jsonschema
import pytest

import prompt_builder


ROOT = Path(__file__).resolve().parents[1]
BUNDLED = ROOT / "configs" / "prompts"
TEMPLATES = {
    "base", "base_compact", "background", "think", "gui", "experience", "self_upgrade"
}


@pytest.fixture
def prompt_dirs(tmp_path, monkeypatch):
    active = tmp_path / "active" / "prompts"
    home = tmp_path / "home" / "prompts"
    bundled = tmp_path / "bundled"
    for directory in (active, home, bundled):
        directory.mkdir(parents=True)
    monkeypatch.setattr(prompt_builder, "YOLO_HOME", active.parent)
    monkeypatch.setattr(prompt_builder, "PROMPTS_DIR", active)
    monkeypatch.setattr(prompt_builder, "_HOME_PROMPTS_DIR", home)
    monkeypatch.setattr(prompt_builder, "_LOCAL_PROMPTS_DIR", bundled)
    monkeypatch.setattr(prompt_builder, "_IS_TESTING", False)
    monkeypatch.setattr(prompt_builder, "_PROMPT_TEMPLATE_CACHE", {})
    return active, home, bundled


def test_partial_override_directory_keeps_bundled_templates(prompt_dirs):
    active, _, bundled = prompt_dirs
    (active / "base.md").write_text("custom base", encoding="utf-8")
    (bundled / "base.md").write_text("bundled base", encoding="utf-8")
    (bundled / "gui.md").write_text("bundled gui", encoding="utf-8")
    assert prompt_builder._load_prompt_template("base") == "custom base"
    assert prompt_builder._load_prompt_template("gui") == "bundled gui"


def test_lookup_and_exposed_variables_have_same_precedence(prompt_dirs, monkeypatch):
    active, home, bundled = prompt_dirs
    name = "prompt_precedence_probe"
    for directory, content in ((active, "active"), (home, "home"), (bundled, "bundled")):
        (directory / f"{name}.md").write_text(content, encoding="utf-8")
    monkeypatch.setattr(prompt_builder, name.upper(), None, raising=False)
    for expected, removed in (("active", active), ("home", home), ("bundled", bundled)):
        prompt_builder._load_and_expose_all_prompts()
        assert prompt_builder._load_prompt_template(name) == expected
        assert getattr(prompt_builder, name.upper()) == expected
        (removed / f"{name}.md").unlink()


@pytest.mark.parametrize("invalid_content", [b"  \n", b"\xff\xfe"])
def test_empty_or_unreadable_override_falls_back(prompt_dirs, invalid_content):
    active, _, bundled = prompt_dirs
    (active / "base.md").write_bytes(invalid_content)
    (bundled / "base.md").write_text("usable default", encoding="utf-8")
    assert prompt_builder._load_prompt_template("base") == "usable default"


def test_tests_ignore_absolute_home_fallback(prompt_dirs, monkeypatch):
    _, home, bundled = prompt_dirs
    (home / "base.md").write_text("personal prompt", encoding="utf-8")
    (bundled / "base.md").write_text("test default", encoding="utf-8")
    monkeypatch.setattr(prompt_builder, "_IS_TESTING", True)
    assert prompt_builder._load_prompt_template("base") == "test default"


def test_cache_distinguishes_paths_with_same_timestamp(prompt_dirs):
    active, _, bundled = prompt_dirs
    local_path = bundled / "base.md"
    local_path.write_text("bundled", encoding="utf-8")
    timestamp = local_path.stat().st_mtime_ns
    assert prompt_builder._load_prompt_template("base") == "bundled"
    override = active / "base.md"
    override.write_text("override", encoding="utf-8")
    os.utime(override, ns=(timestamp, timestamp))
    assert prompt_builder._load_prompt_template("base") == "override"
    override.write_text("updated", encoding="utf-8")
    os.utime(override, ns=(timestamp + 1_000_000_000, timestamp + 1_000_000_000))
    assert prompt_builder._load_prompt_template("base") == "updated"
    override.unlink()
    assert prompt_builder._load_prompt_template("base") == "bundled"


def test_missing_template_returns_none(prompt_dirs):
    assert prompt_builder._load_prompt_template("does_not_exist") is None


@pytest.fixture
def shipped_templates(prompt_dirs, monkeypatch):
    monkeypatch.setattr(prompt_builder, "_LOCAL_PROMPTS_DIR", BUNDLED)
    monkeypatch.setattr(prompt_builder, "_IS_TESTING", True)
    monkeypatch.setattr(
        prompt_builder, "_load_identity_profile",
        lambda: (ROOT / "configs" / "identity.md").read_text(encoding="utf-8"),
    )
    monkeypatch.setenv("YOLO_SYSTEM_PROMPT_VERSION", "unified")


def test_shipped_templates_load_and_render(shipped_templates):
    for name in TEMPLATES:
        template = prompt_builder._load_prompt_template(name)
        assert template == (BUNDLED / f"{name}.md").read_text(encoding="utf-8").strip()
        placeholders = set(re.findall(r"{{(.*?)}}", template))
        if name in {"base", "base_compact"}:
            assert placeholders == {"identity_profile", "basic_facts"}
        else:
            assert not placeholders
    for profile in ("verbose", "compact"):
        messages = prompt_builder.get_initial_messages(profile=profile)
        assert len(messages) == 1 and messages[0]["role"] == "system"
        prompt = messages[0]["content"]
        assert "{{" not in prompt
        assert "Dharshan's Master AI Identity Profile" in prompt
        assert prompt.count("[AUTO_BASIC_FACTS]") == 1
        assert prompt.count("[/AUTO_BASIC_FACTS]") == 1
        if profile == "compact":
            assert len(prompt.split()) < 650
    background = prompt_builder.get_background_initial_messages()[0]["content"]
    # This exact phrase is the runtime's nested-background guard.
    assert "detached background mission" in background.lower()
    assert "{{" not in background


def _builtin_schemas():
    # Parse the literal before optional dependency filtering so the contract is
    # checked for every shipped tool, even on headless/browser-free machines.
    tree = ast.parse((ROOT / "tools" / "__init__.py").read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == "TOOLS_SCHEMAS"
            for target in node.targets
        ):
            schemas = {
                schema["function"]["name"]: schema["function"]
                for schema in ast.literal_eval(node.value)
            }
            retired_node = next(n for n in tree.body if isinstance(n, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == "_RETIRED_GUI_TOOL_NAMES" for t in n.targets
            ))
            retired = ast.literal_eval(retired_node.value)
            return {name: schema for name, schema in schemas.items() if name not in retired}
    raise AssertionError("No built-in tool schemas found")


def test_full_prompt_maps_every_builtin_tool():
    base = (BUNDLED / "base.md").read_text(encoding="utf-8")
    schemas = _builtin_schemas()
    assert all(f"`{name}`" in base for name in schemas)
    # Bare snake_case identifiers must name tools, schema fields, or the
    # documented dispatcher context, rather than tools from another harness.
    fields = {"user_id", "session", "router", "confirm_func"}
    for schema in schemas.values():
        fields.update(schema["parameters"].get("properties", {}))
    templates = "\n".join(
        (BUNDLED / f"{name}.md").read_text(encoding="utf-8") for name in TEMPLATES
    )
    # These are explicitly forbidden example arguments in the GUI directive.
    fields.add("element_id")
    references = set(re.findall(r"`([a-z]+(?:_[a-z]+)+)`", templates))
    assert not references - schemas.keys() - fields


def test_documented_tool_calls_match_current_schemas():
    schemas = _builtin_schemas()
    examples = re.findall(r"```json\n(.*?)\n```", (BUNDLED / "README.md").read_text(encoding="utf-8"), re.DOTALL)
    assert examples
    for example in examples:
        call = json.loads(example)
        schema = schemas[call["name"]]["parameters"]
        assert set(call["arguments"]) <= set(schema.get("properties", {}))
        jsonschema.validate(call["arguments"], schema)

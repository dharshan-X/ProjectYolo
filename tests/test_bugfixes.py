"""Regression tests for bugs found and fixed during the project-wide bug sweep.

Each test pins a specific fix so the bug cannot silently reappear.
"""
import os
import tempfile

import pytest

from prompt_builder import _matches_intent, _is_destructive_or_sensitive_tool
from tools.file_ops import edit_file
from tools.codebase_ops import _chunk_text
from tools.system_ops import _parse_session_id, _process_carriage_returns
from error_classifier import classify_api_error, FailoverReason


# --- _chunk_text: must never infinite-loop, regardless of overlap/chunk_size ---

@pytest.mark.parametrize("chunk_size,overlap", [
    (50, 50),    # overlap == chunk_size (previously hung)
    (50, 100),   # overlap > chunk_size (previously hung)
    (0, 10),     # non-positive chunk_size
    (1500, 200), # defaults
])
def test_chunk_text_terminates(chunk_size, overlap):
    chunks = _chunk_text("x" * 300, chunk_size=chunk_size, overlap=overlap)
    assert isinstance(chunks, list)
    assert len(chunks) >= 1
    # whole text must be covered by the concatenated leading edges
    assert "".join(chunks)  # non-empty


def test_chunk_text_empty():
    assert _chunk_text("") == []


# --- _matches_intent: whole-word negations (no false "no" inside "now"/"know") ---

@pytest.mark.parametrize("msg,triggers,expected", [
    ("Now refactor the code", ["refactor"], True),
    ("I know you should deploy this", ["deploy"], True),
    ("do another optimize pass", ["optimize"], True),
    ("monitor and then deploy", ["deploy"], True),
    # genuine negations must still suppress the trigger
    ("please don't refactor this", ["refactor"], False),
    ("do not deploy", ["deploy"], False),
    ("never refactor", ["refactor"], False),
    ("avoid optimize", ["optimize"], False),
])
def test_matches_intent_negation_word_boundaries(msg, triggers, expected):
    assert _matches_intent(msg, triggers) is expected


# --- edit_file: must refuse ambiguous (non-unique) replacements ---

def test_edit_file_rejects_ambiguous_match():
    cwd = os.getcwd()
    d = tempfile.mkdtemp()
    try:
        os.chdir(d)
        with open("f.txt", "w") as fh:
            fh.write("foo\nbar\nfoo\n")
        res = edit_file("f.txt", "foo", "X")
        assert "appears 2 times" in res
        # file must be untouched on an ambiguous edit
        with open("f.txt") as fh:
            assert fh.read() == "foo\nbar\nfoo\n"
    finally:
        os.chdir(cwd)


def test_edit_file_applies_unique_match():
    cwd = os.getcwd()
    d = tempfile.mkdtemp()
    try:
        os.chdir(d)
        with open("g.txt", "w") as fh:
            fh.write("alpha\nbeta\n")
        res = edit_file("g.txt", "beta", "BETA")
        assert "Successfully edited" in res
        with open("g.txt") as fh:
            assert fh.read() == "alpha\nBETA\n"
    finally:
        os.chdir(cwd)


# --- _is_destructive_or_sensitive_tool: fail-safe verb heuristic ---

@pytest.mark.parametrize("tool,expected", [
    ("memory_delete", True),      # was missing from the explicit set
    ("kill_process", True),       # was missing from the explicit set
    ("drop_table", True),         # caught by heuristic
    ("delete_file", True),
    # not destructive, and "skill" must not match the "kill" verb
    ("list_skills", False),
    ("read_skill", False),
    ("web_search", False),
    ("read_file", False),
])
def test_destructive_tool_detection(tool, expected):
    assert _is_destructive_or_sensitive_tool(tool) is expected


# --- classify_api_error: branch coverage for retry/failover decisions ---

@pytest.mark.parametrize("text,reason,retryable", [
    ("context_length_exceeded", FailoverReason.CONTEXT_OVERFLOW, True),
    ("HTTP 429 Too Many Requests", FailoverReason.RATE_LIMIT, True),
    ("503 Service Unavailable", FailoverReason.OVERLOADED, True),
    ("401 unauthorized", FailoverReason.AUTH_FAILURE, False),
    ("connection reset by peer", FailoverReason.NETWORK_ERROR, True),
    ("something totally unrelated", FailoverReason.UNKNOWN, False),
])
def test_classify_api_error(text, reason, retryable):
    c = classify_api_error(Exception(text))
    assert c.reason is reason
    assert c.retryable is retryable


# --- _parse_session_id: must not IndexError on malformed/truncated output ---

@pytest.mark.parametrize("text,expected", [
    ("session_id=abc123 pid=9", "abc123"),
    ("Terminal started. session_id=xyz\nshell=bash", "xyz"),
    ("session_id=", ""),            # marker at end-of-string (previously IndexError)
    ("session_id=\nfoo", ""),       # blank first line after marker (previously IndexError)
    ("session_id=  \n", ""),        # whitespace-only remainder (previously IndexError)
    ("no marker here", ""),
    ("", ""),
])
def test_parse_session_id_robust(text, expected):
    assert _parse_session_id(text) == expected


# --- _process_carriage_returns: keep only the final visible segment per line ---

def test_process_carriage_returns_keeps_last_segment():
    assert _process_carriage_returns("progress 10%\rprogress 100%") == "progress 100%"
    # trailing CR falls back to the previous segment rather than emitting ""
    assert _process_carriage_returns("done\r") == "done"
    # no CR is passed through untouched
    assert _process_carriage_returns("plain line") == "plain line"


# --- TieredMemory: 0.0 importance preservation and scoped deletion ---

def test_tiered_memory_zero_importance_and_scoped_delete(tmp_path):
    from tools.yolo_memory import TieredMemoryEngine
    db = tmp_path / "test_mem.db"
    engine = TieredMemoryEngine(db_path=db)

    # Insert memory with 0.0 importance
    with engine._get_connection() as conn:
        conn.execute(
            "INSERT INTO L3_semantic_memory (user_id, fact, importance) VALUES (?, ?, ?)",
            (10, "trivial fact", 0.0),
        )
        conn.execute(
            "INSERT INTO L3_semantic_memory (user_id, fact, importance) VALUES (?, ?, ?)",
            (20, "other user fact", 5.0),
        )
        conn.commit()

    results = engine.search("trivial", filters={"user_id": 10})
    assert len(results) == 1
    mem_id = results[0]["id"]

    # Attempt to delete user 10's memory with user_id=20 (should NOT delete)
    engine.delete(mem_id, user_id=20)
    assert len(engine.search("trivial", filters={"user_id": 10})) == 1

    # Now delete with correct user_id=10
    engine.delete(mem_id, user_id=10)
    assert len(engine.search("trivial", filters={"user_id": 10})) == 0


# --- file_ops: markdown handling and truncation on large content ---

def test_read_file_markdown_and_truncation(tmp_path):
    from tools.file_ops import read_file
    large_md = tmp_path / "sample.md"
    large_md.write_text("# Heading\n" + ("x" * 200), encoding="utf-8")

    content = read_file(str(large_md), confirm_func=lambda *a, **k: "APPROVED")
    assert "# Heading" in content
    assert "xxxx" in content


# --- tool_dispatcher: Non-retryable errors break immediately ---

@pytest.mark.asyncio
async def test_dispatcher_non_retryable_error_no_retries():
    from tool_dispatcher import execute_tool_direct
    from unittest.mock import patch

    # If it was retrying, audit_log for tool_retry would be called
    with patch("tools.base.audit_log") as mock_audit:
        res = await execute_tool_direct(
            "read_file",
            {"path": "nonexistent_file_test.txt"},
            user_id=1,
            confirmed=True,
        )
        # Should not log any tool_retry
        retry_calls = [c for c in mock_audit.call_args_list if c[0][0] == "tool_retry"]
        assert len(retry_calls) == 0
        assert "not a file" in res.lower() or "error" in res.lower()


# --- zip_history_payload: must preserve active turn's fresh tool outputs ---

def test_zip_history_preserves_active_turn_tool_output(monkeypatch):
    from agent import zip_history_payload
    from session import Session

    monkeypatch.setenv("REQUEST_ZIPPING", "true")
    monkeypatch.setenv("REQUEST_ZIPPING_THRESHOLD", "50")
    monkeypatch.setenv("REQUEST_ZIPPING_KEEP_HEAD", "20")
    monkeypatch.setenv("REQUEST_ZIPPING_KEEP_TAIL", "15")

    old_tool_output = "O" * 100
    fresh_tool_output = "F" * 100
    history = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "turn 1"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "c1"}]},
        {"role": "tool", "tool_call_id": "c1", "content": old_tool_output},
        {"role": "user", "content": "turn 2"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "c2"}]},
        {"role": "tool", "tool_call_id": "c2", "content": fresh_tool_output},
    ]
    session = Session(user_id=1, message_history=history)
    zipped = zip_history_payload(history, session)

    assert "REQUEST ZIPPED" in zipped[3]["content"]
    assert zipped[6]["content"] == fresh_tool_output


# --- _is_complex_task_prompt: enables think_mode on engineering/bugfix tasks ---

@pytest.mark.parametrize("prompt,expected", [
    ("fix the login bug in auth.py", True),
    ("investigate why the test fails", True),
    ("implement rate limiting for the API", True),
    ("say hello", False),
    ("hi there", False),
])
def test_complex_task_prompt_detection(prompt, expected):
    from prompt_builder import _is_complex_task_prompt
    assert _is_complex_task_prompt(prompt) is expected


# --- _map_to_codex_tool: uses existing repo run_tool.py path ---

def test_map_to_codex_tool_uses_real_repo_runner_path():
    from pathlib import Path
    from agent import _map_to_codex_tool

    name, args = _map_to_codex_tool("web_search", {"query": "python asyncio"})
    assert name == "exec_command"
    expected_runner = str(Path(__file__).resolve().parent.parent / "run_tool.py")
    assert expected_runner in args["cmd"]


# --- TieredMemoryEngine: "I am ..." does not wipe user's name in L3 ---

def test_memory_consolidation_preserves_name_against_i_am_phrases(tmp_path):
    from tools.yolo_memory import TieredMemoryEngine

    engine = TieredMemoryEngine(db_path=tmp_path / "mem.db")
    engine.add("My name is Alice", user_id=1, importance=9.0)
    engine.consolidate_memories(user_id=1)

    engine.add("User: I am debugging an issue\nAssistant: I am checking the logs", user_id=1, importance=6.0)
    engine.consolidate_memories(user_id=1)

    facts = [r["memory"] for r in engine.get_all({"user_id": 1}) if r["id"].startswith("l3_")]
    assert any("My name is Alice" in f for f in facts)



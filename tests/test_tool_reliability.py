import asyncio
import json
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest

import agent
from llm_router import LLMConfig, LLMRouter
from session import Session
from structured_response import parse_response, response_format
from tool_dispatcher import _run_sync_callable, execute_tool_direct
from tool_results import result_is_error
from tools.mcp_manager import MCPManager
from tools.registry import TOOL_REGISTRY


@pytest.mark.parametrize("result", [
    "Error: failed", "PermissionError: denied", "Error executing MCP tool x: timeout",
    '{"status":"error","message":"not found"}', '{"success":false}',
    '{"isError":true}', "[HITL_PENDING]", "Action denied by user", "",
])
def test_failure_results_are_not_success(result):
    assert result_is_error(result)


@pytest.mark.parametrize("docker", [False, True])
def test_shell_preserves_failure_even_with_misleading_stdout(docker):
    from tools.system_ops import run_bash_in_docker, run_bash_locally
    completed = SimpleNamespace(returncode=7, stdout="All done!", stderr="validation failed")
    with patch("tools.system_ops.subprocess.run", return_value=completed):
        result = run_bash_in_docker("check", "test-image") if docker else run_bash_locally("check")
    assert result_is_error(result)
    assert "code 7" in result and "validation failed" in result


@pytest.mark.asyncio
async def test_side_effect_timeout_is_not_retried(monkeypatch):
    target = Mock(side_effect=TimeoutError("response lost after write"))
    monkeypatch.setitem(TOOL_REGISTRY, "test_write_once", target)
    result = await execute_tool_direct("test_write_once", {}, 1)
    assert result_is_error(result)
    target.assert_called_once()


@pytest.mark.asyncio
async def test_cancelled_sync_tool_can_finish_without_invalid_state():
    entered, release = threading.Event(), threading.Event()
    loop = asyncio.get_running_loop()
    errors = []
    previous_handler = loop.get_exception_handler()
    loop.set_exception_handler(lambda _loop, context: errors.append(context))

    def slow_tool():
        entered.set()
        release.wait(2)
        return "finished"

    try:
        task = asyncio.create_task(_run_sync_callable(slow_tool, {}))
        while not entered.is_set():
            await asyncio.sleep(0.001)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        release.set()
        await asyncio.sleep(0.05)
        assert errors == []
    finally:
        release.set()
        loop.set_exception_handler(previous_handler)


@pytest.mark.asyncio
@pytest.mark.parametrize("arguments", [
    {"path": "unused", "content": 123}, {"path": "unused"},
    {"path": "unused", "content": "ok", "invented": True},
])
async def test_invalid_native_tool_arguments_never_execute(monkeypatch, arguments):
    target = Mock(return_value="wrote")
    monkeypatch.setitem(TOOL_REGISTRY, "write_file", target)
    result = await execute_tool_direct("write_file", arguments, 1)
    assert result_is_error(result)
    target.assert_not_called()


@pytest.mark.asyncio
async def test_failed_tool_emits_one_failed_event(monkeypatch):
    target = Mock(return_value="PermissionError: access denied")
    monkeypatch.setitem(TOOL_REGISTRY, "test_failure_event", target)
    events = []

    async def signal(event):
        events.append(event)

    await agent._execute_unanswered_tool_calls([{
        "id": "call-test", "type": "function",
        "function": {"name": "test_failure_event", "arguments": "{}"},
    }], Session(user_id=1, yolo_mode=True), signal)
    results = [json.loads(event.split(":", 1)[1]) for event in events if event.startswith("__TOOL_RESULT__:")]
    assert len(results) == 1
    assert results[0]["success"] is False
    assert results[0]["id"] == "call-test"


@pytest.mark.asyncio
async def test_file_delivery_requires_gateway_acknowledgement(monkeypatch):
    monkeypatch.setitem(TOOL_REGISTRY, "test_send", lambda: "__SEND_FILE__:/tmp/example.txt")
    result = await execute_tool_direct("test_send", {}, 1)
    assert result_is_error(result)
    assert "not acknowledged" in result


@pytest.mark.asyncio
@pytest.mark.parametrize("error_field", ["isError", "is_error"])
async def test_mcp_preserves_error_flag(error_field):
    manager = object.__new__(MCPManager)
    manager._tool_to_server = {"remote_test": "remote"}
    manager._tool_to_original_name = {"remote_test": "original"}
    manager.sessions = {"remote": SimpleNamespace(call_tool=AsyncMock(return_value=SimpleNamespace(
        content=[SimpleNamespace(text="File was not saved")], **{error_field: True},
    )))}
    result = await manager.call_tool("remote_test", {})
    assert result_is_error(result)
    assert "File was not saved" in result


def test_response_schema_is_ordered_and_strict():
    format_ = response_format()
    schema = format_["json_schema"]["schema"]
    assert list(schema["properties"]) == ["thinking", "final_answer"]
    assert schema["required"] == ["thinking", "final_answer"]
    assert schema["additionalProperties"] is False
    assert format_["json_schema"]["strict"] is True


@pytest.mark.parametrize("content", [
    '"done"', '{"thinking":"summary"}', '{"thinking":1,"final_answer":"done"}',
    '{"thinking":"summary","final_answer":""}',
    '{"thinking":"summary","final_answer":"done","extra":true}',
    '{"thinking":"summary","final_answer":"first","final_answer":"second"}',
    '{"final_answer":"done","thinking":"summary"}',
])
def test_response_rejects_invalid_shape_or_order(content):
    with pytest.raises(ValueError):
        parse_response(content)


def _stream(content, finish_reason="stop", tool_calls=None, refusal=None):
    async def chunks():
        yield SimpleNamespace(choices=[SimpleNamespace(
            finish_reason=None,
            delta=SimpleNamespace(content=content, tool_calls=tool_calls, refusal=refusal),
        )])
        yield SimpleNamespace(choices=[SimpleNamespace(
            finish_reason=finish_reason, delta=SimpleNamespace(content=None),
        )])
    return chunks()


def _router_for_stream(stream_factory):
    return SimpleNamespace(
        structured_output_enabled=lambda: True,
        chat_completions=AsyncMock(side_effect=lambda **_kwargs: stream_factory()),
    )


@pytest.mark.asyncio
async def test_structured_stream_only_displays_validated_answer(monkeypatch):
    router = _router_for_stream(lambda: _stream('{"thinking":"evidence summary","final_answer":"Verified answer"}'))
    monkeypatch.setattr(agent, "_get_active_router", lambda _: router)
    session = Session(user_id=1, message_history=[{"role": "system", "content": "base"}])
    signal = AsyncMock()
    result, error = await agent._stream_llm_round(session, [], signal)
    assert error is None
    assert result["content"] == "Verified answer"
    assert "response_format" in router.chat_completions.call_args.kwargs
    assert session.message_history[0]["content"] == "base"
    events = [call.args[0] for call in signal.call_args_list]
    assert "__STREAM__:Verified answer" in events
    assert not any("evidence summary" in event or "final_answer" in event for event in events)


@pytest.mark.asyncio
async def test_invalid_structured_answer_never_streams_or_silently_falls_back(monkeypatch):
    router = _router_for_stream(lambda: _stream("I successfully fixed everything"))
    monkeypatch.setattr(agent, "_get_active_router", lambda _: router)
    signal = AsyncMock()
    result, error = await agent._stream_llm_round(Session(user_id=1), [], signal)
    assert result is None and "invalid structured output" in error
    assert router.chat_completions.await_count == 3
    signal.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["length", "content_filter", None])
async def test_incomplete_structured_stream_is_not_accepted(monkeypatch, reason):
    router = _router_for_stream(lambda: _stream('{"thinking":"summary","final_answer":"done"}', reason))
    monkeypatch.setattr(agent, "_get_active_router", lambda _: router)
    result, error = await agent._stream_llm_round(Session(user_id=1), [], None)
    assert result is None and error


@pytest.mark.asyncio
async def test_structured_mode_preserves_native_tool_calls(monkeypatch):
    call = SimpleNamespace(index=0, model_dump=lambda **_: {
        "index": 0, "id": "real-call", "type": "function",
        "function": {"name": "read_file", "arguments": '{"path":"README.md"}'},
    })
    router = _router_for_stream(lambda: _stream(None, "tool_calls", [call]))
    monkeypatch.setattr(agent, "_get_active_router", lambda _: router)
    result, error = await agent._stream_llm_round(Session(user_id=1), [], None)
    assert error is None and result["tool_calls"][0]["id"] == "real-call"


@pytest.mark.asyncio
async def test_structured_mode_accepts_provider_refusal_without_retry(monkeypatch):
    router = _router_for_stream(lambda: _stream(None, refusal="Cannot comply."))
    monkeypatch.setattr(agent, "_get_active_router", lambda _: router)
    result, error = await agent._stream_llm_round(Session(user_id=1), [], None)
    assert error is None and result["content"] == "Cannot comply."
    router.chat_completions.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["compatible", "anthropic", "gemini"])
async def test_router_forwards_structured_format(provider, monkeypatch):
    monkeypatch.setenv("LLM_RPM_LIMIT", "0")
    router = LLMRouter(LLMConfig(provider, "test-model", "test-key", None))
    request = AsyncMock(return_value="response")
    if provider == "compatible":
        router._openai_client.chat.completions.create = request
    else:
        monkeypatch.setattr("llm_router.litellm_acompletion", request)
    format_ = response_format()
    await router.chat_completions(messages=[], tools=[], response_format=format_)
    assert request.call_args.kwargs["response_format"] == format_


@pytest.mark.parametrize("model,enabled", [
    ("gpt-4o-mini", True), ("gpt-4o-2024-05-13", False),
    ("gpt-4.1", True), ("gpt-3.5-turbo", False), ("gpt-4o-audio-preview", False),
])
def test_structured_auto_uses_known_supported_models(monkeypatch, model, enabled):
    monkeypatch.setenv("YOLO_STRUCTURED_OUTPUT", "auto")
    router = LLMRouter(LLMConfig("openai", model, "test-key", None))
    assert router.structured_output_enabled() is enabled


def test_custom_provider_requires_explicit_schema_opt_in(monkeypatch):
    router = LLMRouter(LLMConfig("compatible", "gpt-4o-mini", None, "http://localhost:9/v1"))
    monkeypatch.setenv("YOLO_STRUCTURED_OUTPUT", "auto")
    assert router.structured_output_enabled() is False
    monkeypatch.setenv("YOLO_STRUCTURED_OUTPUT", "on")
    assert router.structured_output_enabled() is True


def test_gui_observation_fails_without_evidence(monkeypatch):
    from tools.gui import engine
    from tools.gui.config import GUIConfig
    monkeypatch.setattr(engine, "get_atspi_elements", lambda: [])
    monkeypatch.setattr(engine, "_take_screenshot_pil", Mock(side_effect=RuntimeError("no display")))
    with pytest.raises(RuntimeError, match="No screen or accessibility observation"):
        engine.capture_state(GUIConfig())


def test_explicit_memory_save_is_retained_and_delete_is_user_scoped(tmp_path, monkeypatch):
    from tools.memory_ops import memory_add, memory_delete
    from tools.yolo_memory import TieredMemoryEngine
    engine = TieredMemoryEngine(db_path=tmp_path / "memory.db")
    monkeypatch.setattr("tools.memory_ops.get_memory", lambda: engine)
    assert not result_is_error(memory_add(10, "blue"))
    memories = engine.search("blue", filters={"user_id": 10})
    assert len(memories) == 1
    memory_id = memories[0]["id"]
    assert result_is_error(memory_delete(memory_id, user_id=20))
    assert len(engine.search("blue", filters={"user_id": 10})) == 1
    assert not result_is_error(memory_delete(memory_id, user_id=10))
    assert result_is_error(memory_delete(memory_id, user_id=10))


@pytest.mark.asyncio
async def test_mcp_refresh_updates_schema_without_name_collision():
    manager = object.__new__(MCPManager)
    manager._tool_to_server = {"remote_test": "remote", "remote__read_file": "other"}
    manager._tool_to_original_name = {"remote_test": "remote_test", "remote__read_file": "read_file"}
    manager.tool_schemas = [{"type": "function", "function": {
        "name": "remote_test", "description": "old", "parameters": {"type": "object"},
    }}]
    updated = {"type": "object", "properties": {"new_arg": {"type": "string"}}}
    manager.sessions = {"remote": SimpleNamespace(list_tools=AsyncMock(return_value=SimpleNamespace(tools=[
        SimpleNamespace(name="remote_test", description="new", input_schema=updated),
        SimpleNamespace(name="read_file", description="remote read", input_schema={"type": "object"}),
    ])))}
    result = await manager.refresh_tools()
    assert manager.tool_schemas[0]["function"]["parameters"] == updated
    assert result["added"] == ["remote__read_file__2"]
    assert manager._tool_to_server["remote__read_file"] == "other"


@pytest.mark.asyncio
async def test_mcp_server_returns_protocol_error_flag():
    from yolo_mcp_server import _call_tool_result
    result = await _call_tool_result("nonexistent_tool", {})
    assert result.model_dump(by_alias=True)["isError"] is True


@pytest.mark.asyncio
async def test_injected_swarm_context_is_validated_after_injection(monkeypatch):
    captured = {}

    async def worker_tool(swarm_id, task_id, role, message):
        captured.update(swarm_id=swarm_id, task_id=task_id, role=role, message=message)
        return "sent"

    monkeypatch.setitem(TOOL_REGISTRY, "broadcast_swarm_message", worker_tool)
    monkeypatch.setattr("tool_dispatcher.get_worker_details", lambda _: {"swarm_id": "trusted-swarm", "role": "worker"})
    session = Session(user_id=1, task_id="trusted-task")
    result = await execute_tool_direct("broadcast_swarm_message", {"message": "ready"}, 1, session=session)
    assert result == "sent"
    assert captured["swarm_id"] == "trusted-swarm"


@pytest.mark.asyncio
async def test_batched_native_tools_run_in_order(monkeypatch):
    state = []

    async def write():
        await asyncio.sleep(0.01)
        state.append("written")
        return "write complete"

    async def read():
        return "read after write" if state else "read stale state"

    monkeypatch.setitem(TOOL_REGISTRY, "test_ordered_write", write)
    monkeypatch.setitem(TOOL_REGISTRY, "test_ordered_read", read)
    session = Session(user_id=1, yolo_mode=True)
    calls = [{"id": name, "function": {"name": name, "arguments": "{}"}} for name in ("test_ordered_write", "test_ordered_read")]
    await agent._execute_unanswered_tool_calls(calls, session, None)
    assert session.message_history[-1]["content"] == "read after write"

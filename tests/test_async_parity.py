"""Keep BaseAgent's synchronous wrapper and async runtime behavior equivalent."""

from __future__ import annotations

import asyncio
import json
from threading import Event
from types import SimpleNamespace

import pytest
from langchain_core.tools import StructuredTool

from agents.knowledge_agent import KnowledgeAgent
from core.approval import ApprovalBroker
from core.cancellation import (
    AgentRunCancelled,
    bind_cancellation,
    reset_cancellation,
)
from tools.risk import ToolRisk, set_tool_risk
from usage.manager import UsageManager


class SequenceModel:
    """Minimal model supporting both legacy invoke and native ainvoke."""

    def __init__(self, responses):
        self.responses = list(responses)

    def bind_tools(self, _tools):
        return self

    def invoke(self, _messages):
        return self.responses.pop(0)

    async def ainvoke(self, _messages):
        await asyncio.sleep(0)
        return self.responses.pop(0)


def _response(content="", tool_calls=None):
    return SimpleNamespace(
        content=content,
        tool_calls=tool_calls or [],
        usage_metadata={"input_tokens": 2, "output_tokens": 1},
    )


def _call(name="echo", value="ok", call_id="call-1"):
    return {"id": call_id, "name": name, "args": {"value": value}}


def _tool(function, risk=None):
    tool = StructuredTool.from_function(function)
    return set_tool_risk(
        tool,
        risk or ToolRisk("read", "测试读取", "never"),
    )


def _comparable(result):
    copied = dict(result)
    copied.pop("run_id")
    for item in copied["tool_trace"]:
        item.pop("duration_ms", None)
        item.pop("approval_id", None)
    return copied


def test_offline_response_parity():
    sync_agent = KnowledgeAgent(None, "local")
    async_agent = KnowledgeAgent(None, "local")

    sync_result = sync_agent.run("分析任务", "analysis")
    async_result = asyncio.run(async_agent.arun("分析任务", "analysis"))

    assert _comparable(sync_result) == _comparable(async_result)


def test_single_tool_success_parity():
    def echo(value: str) -> str:
        """Echo one test value."""
        return value

    responses = [_response(tool_calls=[_call()]), _response("done")]
    sync_agent = KnowledgeAgent(
        SequenceModel(responses.copy()),
        "qwen",
        tools=[_tool(echo)],
    )
    async_agent = KnowledgeAgent(
        SequenceModel(responses.copy()),
        "qwen",
        tools=[_tool(echo)],
    )

    sync_result = sync_agent.run("call", "research", run_id="same-run")
    async_result = asyncio.run(
        async_agent.arun("call", "research", run_id="same-run")
    )

    assert _comparable(sync_result) == _comparable(async_result)
    assert sync_result["tool_trace"][0]["success"] is True


def test_tool_exception_parity():
    def explode(value: str) -> str:
        """Raise a deterministic test failure."""
        raise ValueError(value)

    responses = [
        _response(tool_calls=[_call(name="explode", value="boom")]),
        _response("handled"),
    ]
    sync_agent = KnowledgeAgent(
        SequenceModel(responses.copy()),
        "qwen",
        tools=[_tool(explode)],
    )
    async_agent = KnowledgeAgent(
        SequenceModel(responses.copy()),
        "qwen",
        tools=[_tool(explode)],
    )

    sync_result = sync_agent.run("call", "research", run_id="same-run")
    async_result = asyncio.run(
        async_agent.arun("call", "research", run_id="same-run")
    )

    assert _comparable(sync_result) == _comparable(async_result)
    assert "ValueError: boom" in sync_result["tool_trace"][0]["summary"]


def test_approval_denied_parity():
    def write_value(value: str) -> str:
        """Return a value that must never execute in this test."""
        raise AssertionError(value)

    risky_tool = _tool(
        write_value,
        ToolRisk("write", "测试写入", "always"),
    )

    def run(use_async: bool):
        broker = ApprovalBroker(timeout_seconds=1)

        def deny(event):
            if event["type"] == "approval_required":
                broker.resolve(event["approval_id"], False)

        agent = KnowledgeAgent(
            SequenceModel(
                [_response(tool_calls=[_call(name="write_value")]), _response("done")]
            ),
            "qwen",
            tools=[risky_tool],
        )
        if use_async:
            return asyncio.run(
                agent.arun(
                    "write",
                    "coding",
                    run_id="same-run",
                    approval_broker=broker,
                    progress_callback=deny,
                )
            )
        return agent.run(
            "write",
            "coding",
            run_id="same-run",
            approval_broker=broker,
            progress_callback=deny,
        )

    assert _comparable(run(False)) == _comparable(run(True))


def test_tool_round_limit_parity(monkeypatch):
    monkeypatch.setattr("core.agent.MAX_TOOL_ROUNDS", 2)
    responses = [
        _response(tool_calls=[_call(call_id=f"call-{index}")])
        for index in range(3)
    ]

    def echo(value: str) -> str:
        """Echo one test value."""
        return value

    sync_agent = KnowledgeAgent(
        SequenceModel(responses.copy()),
        "qwen",
        tools=[_tool(echo)],
    )
    async_agent = KnowledgeAgent(
        SequenceModel(responses.copy()),
        "qwen",
        tools=[_tool(echo)],
    )

    sync_result = sync_agent.run("loop", "research", run_id="same-run")
    async_result = asyncio.run(
        async_agent.arun("loop", "research", run_id="same-run")
    )

    assert _comparable(sync_result) == _comparable(async_result)
    assert sync_result["tool_trace"][-1]["name"] == "agent_tool_round_limit"


def test_cancellation_parity():
    event = Event()
    event.set()
    token = bind_cancellation(event)
    try:
        with pytest.raises(AgentRunCancelled):
            KnowledgeAgent(SequenceModel([_response("no")]), "qwen").run(
                "stop",
                "research",
            )
        with pytest.raises(AgentRunCancelled):
            asyncio.run(
                KnowledgeAgent(
                    SequenceModel([_response("no")]),
                    "qwen",
                ).arun("stop", "research")
            )
    finally:
        reset_cancellation(token)


def test_usage_kind_and_count_parity(tmp_path):
    def echo(value: str) -> dict[str, int | str]:
        """Return one value plus provider-like usage metadata."""
        return {"value": value, "input_tokens": 3}

    def execute(path, use_async):
        agent = KnowledgeAgent(
            SequenceModel([_response(tool_calls=[_call()]), _response("done")]),
            "qwen",
            tools=[_tool(echo)],
            usage=UsageManager(path),
        )
        if use_async:
            asyncio.run(agent.arun("call", "research"))
        else:
            agent.run("call", "research")
        return [
            (event["provider"], event["kind"], event["success"])
            for event in (
                json.loads(line)
                for line in path.read_text(encoding="utf-8").splitlines()
            )
        ]

    assert execute(tmp_path / "sync.jsonl", False) == execute(
        tmp_path / "async.jsonl",
        True,
    )


def test_run_rejects_an_existing_event_loop():
    async def invoke_sync_wrapper():
        with pytest.raises(RuntimeError, match="await agent.arun"):
            KnowledgeAgent(None, "local").run("bad", "analysis")

    asyncio.run(invoke_sync_wrapper())

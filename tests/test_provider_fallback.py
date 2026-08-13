"""Auto provider fallback preserves permissions and reports the actual model."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from langchain_core.tools import StructuredTool

from agents.knowledge_agent import KnowledgeAgent
from core.execution.cancellation import AgentRunCancelled
from core.provider_circuit import ProviderCircuitOpen
from tools.risk import ToolRisk, set_tool_risk
from usage.manager import UsageManager


class SequenceModel:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = 0
        self.bound_tools: list[list[str]] = []

    def bind_tools(self, tools):
        self.bound_tools.append([tool.name for tool in tools])
        return self

    async def ainvoke(self, _messages):
        self.calls += 1
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def message(content: str, *, tool_calls=None):
    return SimpleNamespace(
        content=content,
        tool_calls=tool_calls or [],
        usage_metadata={"input_tokens": 2, "output_tokens": 1},
        response_metadata={},
    )


def test_primary_success_never_calls_standby(tmp_path):
    primary = SequenceModel([message("Qwen answer")])
    standby = SequenceModel([message("OpenAI answer")])
    agent = KnowledgeAgent(primary, "qwen", usage=UsageManager(tmp_path / "usage.jsonl"))
    agent.model_fallbacks = [("openai", standby)]

    result = agent.run("直接回答", "research")

    assert result["result"] == "Qwen answer"
    assert result["mode"] == "qwen"
    assert result["model_fallback"] is None
    assert primary.calls == 1
    assert standby.calls == 0


def test_primary_failure_uses_standby_and_attributes_usage(tmp_path):
    usage = UsageManager(tmp_path / "usage.jsonl")
    primary = SequenceModel([RuntimeError("Qwen unavailable")])
    standby = SequenceModel([message("OpenAI answer")])
    agent = KnowledgeAgent(primary, "qwen", usage=usage)
    agent.model_fallbacks = [("openai", standby)]

    result = agent.run("直接回答", "research")
    summary = usage.summary()["providers"]

    assert result["result"] == "OpenAI answer"
    assert result["mode"] == "openai"
    assert result["model_fallback"] == {
        "from": "qwen",
        "to": "openai",
        "failed_providers": ["qwen"],
        "reason_code": "provider_invocation_failed",
    }
    assert summary["qwen"]["failures"] == 1
    assert summary["openai"]["successes"] == 1


def test_fallback_binds_same_tools_and_stays_selected_for_later_rounds(tmp_path):
    def echo_tool(text: str) -> str:
        """Return input."""
        return text

    tool = set_tool_risk(
        StructuredTool.from_function(echo_tool),
        ToolRisk("read", "测试读取", "never"),
    )
    primary = SequenceModel([RuntimeError("Qwen unavailable")])
    standby = SequenceModel(
        [
            message(
                "",
                tool_calls=[
                    {"id": "call-1", "name": "echo_tool", "args": {"text": "证据"}}
                ],
            ),
            message("已基于工具结果完成"),
        ]
    )
    agent = KnowledgeAgent(primary, "qwen", tools=[tool])
    agent.model_fallbacks = [("openai", standby)]

    result = agent.run("调用 echo_tool 后回答", "research")

    assert result["result"] == "已基于工具结果完成"
    assert result["mode"] == "openai"
    assert primary.bound_tools == [["echo_tool"]]
    assert standby.bound_tools == [["echo_tool"]]
    assert primary.calls == 1
    assert standby.calls == 2
    assert result["tool_trace"][0]["success"] is True


def test_cancellation_does_not_try_standby():
    primary = SequenceModel([AgentRunCancelled("stopped")])
    standby = SequenceModel([message("must not run")])
    agent = KnowledgeAgent(primary, "qwen")
    agent.model_fallbacks = [("openai", standby)]

    with pytest.raises(AgentRunCancelled):
        agent.run("执行", "research")
    assert standby.calls == 0


def test_open_primary_circuit_uses_standby_without_counting_provider_failure(tmp_path):
    usage = UsageManager(tmp_path / "usage.jsonl")
    primary = SequenceModel(
        [ProviderCircuitOpen("qwen", "2026-08-12T00:00:00+00:00", "network_error")]
    )
    standby = SequenceModel([message("OpenAI answer")])
    agent = KnowledgeAgent(primary, "qwen", usage=usage)
    agent.model_fallbacks = [("openai", standby)]

    result = agent.run("直接回答", "research")
    summary = usage.summary()["providers"]

    assert result["mode"] == "openai"
    assert result["model_fallback"] == {
        "from": "qwen",
        "to": "openai",
        "failed_providers": ["qwen"],
        "reason_code": "provider_circuit_open",
        "circuit_skipped_providers": ["qwen"],
    }
    assert summary["qwen"]["failures"] == 0
    assert summary["qwen"]["successes"] == 1

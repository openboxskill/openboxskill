"""Prove long tool output is externalized, redacted, and recoverable."""

from __future__ import annotations

import asyncio

from langchain_core.messages import AIMessage, ToolMessage

from config.settings import Settings
from core.agent import BaseAgent
from core.tool_output_store import ToolOutputStore
from tools.defaults import build_agent_tools
from tools.registry import ToolRegistry
from tools.risk import ToolRisk, resolve_tool_risk


def test_long_output_uses_opaque_reference_and_online_compressor(tmp_path):
    secret = "sk-" + ("z" * 30)
    raw_output = ("large output line\n" * 3_000) + secret

    def large_tool() -> str:
        return raw_output

    registry = ToolRegistry()
    tool = registry.register_function(
        large_tool,
        name="large_tool",
        description="Return a long result.",
        risk=ToolRisk("read", "read long result", "never"),
    )

    class Model:
        def __init__(self):
            self.workflow_calls = 0
            self.tool_message = ""
            self.compressor_input = ""

        def bind_tools(self, _tools):
            return self

        async def ainvoke(self, messages):
            if "把工具输出压缩" in str(messages[0].content):
                self.compressor_input = str(messages[-1].content)
                return AIMessage(content="压缩后的事实摘要")
            self.workflow_calls += 1
            if self.workflow_calls == 1:
                return AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": "large_tool",
                            "args": {},
                            "id": "call-long",
                            "type": "tool_call",
                        }
                    ],
                )
            tool_message = next(
                message for message in reversed(messages) if isinstance(message, ToolMessage)
            )
            self.tool_message = str(tool_message.content)
            return AIMessage(content="已读取长输出")

    store = ToolOutputStore(tmp_path / "outputs")
    model = Model()
    agent = BaseAgent(
        name="test",
        role="test",
        system_prompt="test",
        model=model,
        model_provider="qwen",
        tools=[tool],
        tool_output_store=store,
    )

    result = asyncio.run(agent.arun("执行", "analysis", run_id="run-long"))

    trace = result["tool_trace"][0]
    reference_id = trace["reference_id"]
    assert reference_id.startswith("toolout_")
    assert reference_id in model.tool_message
    assert "压缩后的事实摘要" in model.tool_message
    assert secret not in model.tool_message
    assert secret not in model.compressor_input
    assert "[REDACTED]" in store.read(
        reference_id,
        max(0, trace["token_count"] - 100),
        100,
    )


def test_storage_failure_degrades_to_bounded_local_summary(tmp_path):
    store = ToolOutputStore(
        tmp_path / "outputs",
        single_file_max_bytes=1_024,
        total_max_bytes=2_048,
    )
    events = []
    agent = BaseAgent(
        name="test",
        role="test",
        system_prompt="test",
        tool_output_store=store,
    )

    content, reference = asyncio.run(
        agent._prepare_tool_content(
            "run",
            "large_tool",
            "内容 " * 5_000,
            events.append,
        )
    )

    assert reference is None
    assert content
    assert any(event["type"] == "tool_output_store_failed" for event in events)


def test_read_tool_output_is_registered_as_read_risk(tmp_path):
    store = ToolOutputStore(tmp_path / "outputs")
    reference = store.save("run", "tool", "paged content")
    tools = build_agent_tools(
        Settings(_env_file=None, llm_provider="local"),
        tool_output_store=store,
    )
    tool = next(item for item in tools if item.name == "read_tool_output")

    assert resolve_tool_risk(tool, {}).level == "read"
    result = tool.invoke(
        {
            "reference_id": reference["reference_id"],
            "offset_tokens": 0,
            "limit_tokens": 10,
        }
    )
    assert "paged content" in result

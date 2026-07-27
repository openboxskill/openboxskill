"""Verify the post-verification response boundary in isolation."""

from __future__ import annotations

import asyncio
import json

from langchain_core.messages import AIMessage

from core.final_response import FinalResponseComposer
from usage.manager import UsageManager


def _outcome(draft="执行草稿"):
    return {
        "status": "success",
        "evidence": [{"name": "test", "success": True}],
        "draft": draft,
        "tool_trace": [{"name": "test", "success": True}],
    }


def test_complex_response_uses_model_without_tools_and_records_usage(tmp_path):
    class Model:
        def __init__(self):
            self.messages = None

        async def ainvoke(self, messages):
            self.messages = messages
            return AIMessage(
                content="最终答复",
                usage_metadata={
                    "input_tokens": 7,
                    "output_tokens": 3,
                    "total_tokens": 10,
                },
            )

    model = Model()
    usage_path = tmp_path / "usage.jsonl"
    composer = FinalResponseComposer(model, "qwen", UsageManager(usage_path))

    content, mode = asyncio.run(
        composer.compose(
            request="修复问题",
            task_type="coding",
            outcome=_outcome(),
            verification={"status": "complete", "reason": "证据充足"},
        )
    )

    assert (content, mode) == ("最终答复", "model")
    assert len(model.messages) == 2
    assert "执行草稿" in str(model.messages[-1].content)
    event = json.loads(usage_path.read_text(encoding="utf-8"))
    assert event["kind"] == "final_response"
    assert event["input_tokens"] == 7
    assert event["output_tokens"] == 3


def test_conversation_reuses_verified_draft_without_second_model_call(tmp_path):
    class Model:
        async def ainvoke(self, _messages):
            raise AssertionError("conversation must not make a second model call")

    composer = FinalResponseComposer(
        Model(),
        "qwen",
        UsageManager(tmp_path / "usage.jsonl"),
    )

    content, mode = asyncio.run(
        composer.compose(
            request="你好",
            task_type="conversation",
            outcome=_outcome("你好，我在"),
            verification={"status": "complete", "reason": "普通对话"},
        )
    )

    assert (content, mode) == ("你好，我在", "draft")
    assert not (tmp_path / "usage.jsonl").exists()


def test_final_response_failure_falls_back_to_verified_draft(tmp_path):
    class Model:
        async def ainvoke(self, _messages):
            raise RuntimeError("provider unavailable")

    usage_path = tmp_path / "usage.jsonl"
    composer = FinalResponseComposer(Model(), "qwen", UsageManager(usage_path))

    content, mode = asyncio.run(
        composer.compose(
            request="分析问题",
            task_type="analysis",
            outcome=_outcome("有证据的草稿"),
            verification={"status": "complete", "reason": "证据充足"},
        )
    )

    assert (content, mode) == ("有证据的草稿", "fallback")
    event = json.loads(usage_path.read_text(encoding="utf-8"))
    assert event["kind"] == "final_response"
    assert event["success"] is False

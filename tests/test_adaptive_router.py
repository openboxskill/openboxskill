"""Exercise rule, shadow, and confidence-gated LLM router modes."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

from core.router import AdaptiveRouter, LLMRouteDecision
from usage.manager import UsageManager


class FakeRunnable:
    def __init__(self, decision: LLMRouteDecision) -> None:
        self.decision = decision
        self.calls = 0
        self.messages = None

    async def ainvoke(self, messages):
        self.calls += 1
        self.messages = messages
        return {
            "raw": SimpleNamespace(usage_metadata={"input_tokens": 5, "output_tokens": 2}),
            "parsed": self.decision,
            "parsing_error": None,
        }


class FakeDecisionModel:
    def __init__(self, decision: LLMRouteDecision) -> None:
        self.runnable = FakeRunnable(decision)

    def with_structured_output(self, schema, *, include_raw=False, **_kwargs):
        assert schema is LLMRouteDecision
        assert include_raw is True
        return self.runnable


def _router(mode, model, tmp_path, floor=0.6):
    return AdaptiveRouter(
        mode=mode,
        decision_model=model,
        confidence_floor=floor,
        timeout_seconds=1,
        usage=UsageManager(tmp_path / "usage.jsonl"),
        usage_provider="qwen" if model else "local",
    )


def test_shadow_records_llm_disagreement_but_keeps_rule_route(tmp_path):
    model = FakeDecisionModel(
        LLMRouteDecision(
            task_type="research",
            confidence=0.95,
            reason="需要查资料",
        )
    )

    outcome = asyncio.run(_router("shadow", model, tmp_path).route_with_context("修复 Python bug"))

    assert outcome.selected.task_type == "coding"
    assert outcome.rule.task_type == "coding"
    assert outcome.llm.task_type == "research"
    assert outcome.effective_mode == "rule"
    assert outcome.agreement is False
    assert model.runnable.calls == 1


def test_llm_mode_uses_high_confidence_and_derives_agent_in_code(tmp_path):
    model = FakeDecisionModel(
        LLMRouteDecision(
            task_type="research",
            confidence=0.9,
            reason="需要研究",
        )
    )

    outcome = asyncio.run(_router("llm", model, tmp_path).route_with_context("修复 Python bug"))

    assert outcome.selected.task_type == "research"
    assert outcome.selected.agent_name == "knowledge_agent"
    assert outcome.effective_mode == "llm"


def test_action_intent_guard_overrides_high_confidence_conversation_route(tmp_path):
    model = FakeDecisionModel(
        LLMRouteDecision(
            task_type="conversation",
            confidence=0.99,
            reason="用户在讨论表达风格",
        )
    )

    outcome = asyncio.run(
        _router("llm", model, tmp_path).route_with_context(
            "按照这篇文章调整一下我们的对话的AI味，还有各种输出文字都要注意"
        )
    )

    assert outcome.selected.task_type == "coding"
    assert outcome.selected.agent_name == "work_agent"
    assert outcome.effective_mode == "rule"
    assert outcome.fallback_reason == "action_intent_guard"
    assert outcome.llm is None
    assert outcome.agreement is None
    assert model.runnable.calls == 0
    assert not (tmp_path / "usage.jsonl").exists()


def test_action_intent_guard_recognizes_plain_change_word_for_ui_files(tmp_path):
    model = FakeDecisionModel(
        LLMRouteDecision(
            task_type="conversation",
            confidence=0.99,
            reason="用户在讨论界面",
        )
    )

    outcome = asyncio.run(
        _router("llm", model, tmp_path).route_with_context(
            "把挡住会话列表的项目动作弹层改掉，前端代码在两个文件里"
        )
    )

    assert outcome.selected.task_type == "coding"
    assert outcome.selected.agent_name == "work_agent"
    assert outcome.fallback_reason == "action_intent_guard"
    assert model.runnable.calls == 0


def test_llm_mode_falls_back_below_confidence_floor(tmp_path):
    model = FakeDecisionModel(
        LLMRouteDecision(
            task_type="research",
            confidence=0.59,
            reason="不确定",
        )
    )

    outcome = asyncio.run(
        _router("llm", model, tmp_path, floor=0.6).route_with_context("修复 Python bug")
    )

    assert outcome.selected.task_type == "coding"
    assert outcome.effective_mode == "rule"
    assert outcome.fallback_reason == "low_confidence"


def test_local_provider_forces_rule_without_model_call(tmp_path):
    outcome = asyncio.run(_router("llm", None, tmp_path).route_with_context("研究向量数据库"))

    assert outcome.selected.task_type == "research"
    assert outcome.effective_mode == "rule"
    assert outcome.fallback_reason == "local_or_unavailable"
    assert not (tmp_path / "usage.jsonl").exists()


def test_llm_router_bounds_and_redacts_follow_up_context_and_records_usage(tmp_path):
    model = FakeDecisionModel(
        LLMRouteDecision(
            task_type="coding",
            confidence=0.8,
            reason="继续代码任务",
        )
    )
    context = [
        {
            "role": "user",
            "content": f"message-{index} token=secret-{index} " + ("x" * 300),
        }
        for index in range(8)
    ]

    asyncio.run(_router("shadow", model, tmp_path).route_with_context("继续", context))

    prompt = json.loads(model.runnable.messages[1].content)
    assert len(prompt["recent_context"]) == 6
    assert all(len(item["content"]) <= 200 for item in prompt["recent_context"])
    assert all("secret-" not in item["content"] for item in prompt["recent_context"])
    event = json.loads((tmp_path / "usage.jsonl").read_text(encoding="utf-8"))
    assert event["kind"] == "router_decision"
    assert event["success"] is True

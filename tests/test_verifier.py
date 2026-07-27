"""Prove that model judgments cannot override verifier invariants."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

from core.verifier import (
    AdaptiveVerifier,
    LLMVerificationVerdict,
    enforce_verification_invariants,
)
from usage.manager import UsageManager


class Runnable:
    def __init__(self, verdict) -> None:
        self.verdict = verdict
        self.calls = 0
        self.messages = None

    async def ainvoke(self, messages):
        self.calls += 1
        self.messages = messages
        return {
            "raw": SimpleNamespace(usage_metadata={}),
            "parsed": self.verdict,
            "parsing_error": None,
        }


class Model:
    def __init__(self, verdict) -> None:
        self.runnable = Runnable(verdict)

    def with_structured_output(self, _schema, *, include_raw=False, **_kwargs):
        assert include_raw is True
        return self.runnable


def _verifier(mode, model):
    return AdaptiveVerifier(
        mode=mode,
        decision_model=model,
        timeout_seconds=1,
        usage=None,
        usage_provider="qwen" if model else "local",
    )


def test_llm_complete_cannot_override_missing_tool_evidence():
    model = Model(
        LLMVerificationVerdict(
            status="complete",
            reason="看起来完成",
            confidence=1,
        )
    )

    verdict = asyncio.run(
        _verifier("llm", model).verify(
            {"requires_tools": True, "max_iterations": 3},
            {"mode": "qwen", "tool_trace": [], "result": "完成"},
            1,
        )
    )

    assert verdict["status"] == "retry"
    assert verdict["verification_mode"] == "invariant"
    assert model.runnable.calls == 0


def test_llm_retry_at_iteration_limit_becomes_incomplete():
    model = Model(
        LLMVerificationVerdict(
            status="retry",
            reason="再完善一次",
            confidence=0.8,
        )
    )

    verdict = asyncio.run(
        _verifier("llm", model).verify(
            {
                "requires_tools": False,
                "max_iterations": 2,
                "steps": ["一", "二", "三", "四", "五"],
            },
            {"mode": "qwen", "tool_trace": [], "result": "已有结果"},
            2,
        )
    )

    assert verdict["status"] == "incomplete"
    assert verdict["retry"] is False
    assert verdict["verdict_conflict"] is True


def test_rule_llm_conflict_is_observable():
    model = Model(
        LLMVerificationVerdict(
            status="incomplete",
            reason="缺少实质结论",
            confidence=0.9,
        )
    )

    verdict = asyncio.run(
        _verifier("auto", model).verify(
            {
                "requires_tools": False,
                "max_iterations": 3,
                "planning_mode": "llm",
                "steps": ["分析"],
            },
            {"mode": "qwen", "tool_trace": [], "result": "内容"},
            1,
        )
    )

    assert verdict["rule_verdict"]["status"] == "complete"
    assert verdict["llm_verdict"]["status"] == "incomplete"
    assert verdict["verdict_conflict"] is True


def test_local_mode_uses_rule_without_model():
    verdict = asyncio.run(
        _verifier("llm", None).verify(
            {"requires_tools": True, "max_iterations": 3},
            {"mode": "local", "tool_trace": [], "result": "本地答复"},
            1,
        )
    )

    assert verdict["status"] == "complete"
    assert verdict["verification_mode"] == "rule"


def test_denied_tool_is_never_complete():
    verdict = asyncio.run(
        _verifier("rule", None).verify(
            {"requires_tools": True, "max_iterations": 3},
            {
                "mode": "qwen",
                "tool_trace": [
                    {
                        "name": "delete_workspace_path",
                        "success": False,
                        "approval": "denied",
                    }
                ],
            },
            1,
        )
    )

    assert verdict["status"] == "incomplete"
    assert verdict["retry"] is False


def test_declared_artifact_must_exist(tmp_path):
    missing = tmp_path / "report.md"
    before_limit = enforce_verification_invariants(
        {"required_artifacts": [str(missing)], "max_iterations": 2},
        {"mode": "qwen", "tool_trace": []},
        1,
    )
    at_limit = enforce_verification_invariants(
        {"required_artifacts": [str(missing)], "max_iterations": 2},
        {"mode": "qwen", "tool_trace": []},
        2,
    )

    assert before_limit["status"] == "retry"
    assert at_limit["status"] == "incomplete"


def test_verifier_redacts_input_and_records_own_usage_kind(tmp_path):
    model = Model(
        LLMVerificationVerdict(
            status="complete",
            reason="证据充分",
            confidence=0.8,
        )
    )
    usage_path = tmp_path / "usage.jsonl"
    verifier = AdaptiveVerifier(
        mode="auto",
        decision_model=model,
        timeout_seconds=1,
        usage=UsageManager(usage_path),
        usage_provider="qwen",
    )

    asyncio.run(
        verifier.verify(
            {
                "goal": "分析 token=private-value",
                "steps": ["检查 api_key=another-private"],
                "planning_mode": "llm",
                "requires_tools": False,
                "max_iterations": 3,
            },
            {"mode": "qwen", "tool_trace": [], "result": "完成"},
            1,
        )
    )

    prompt = model.runnable.messages[1].content
    event = json.loads(usage_path.read_text(encoding="utf-8"))
    assert "private-value" not in prompt
    assert "another-private" not in prompt
    assert event["kind"] == "verifier_decision"
    assert event["success"] is True

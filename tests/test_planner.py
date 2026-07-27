"""Verify complexity gating and hard validation around model plans."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from core.planner import AdaptivePlanner, LLMExecutionPlan, PlanStep, is_complex_request


class Runnable:
    def __init__(self, parsed) -> None:
        self.parsed = parsed
        self.calls = 0

    async def ainvoke(self, _messages):
        self.calls += 1
        return {
            "raw": SimpleNamespace(usage_metadata={}),
            "parsed": self.parsed,
            "parsing_error": None,
        }


class Model:
    def __init__(self, parsed) -> None:
        self.runnable = Runnable(parsed)

    def with_structured_output(self, _schema, *, include_raw=False, **_kwargs):
        assert include_raw is True
        return self.runnable


def _planner(mode, model):
    return AdaptivePlanner(
        mode=mode,
        decision_model=model,
        timeout_seconds=1,
        usage=None,
        usage_provider="qwen" if model else "local",
    )


def test_auto_skips_simple_conversation_without_model_call():
    model = Model(LLMExecutionPlan(steps=[PlanStep(id="1", description="回答", needs_tool=False)]))

    plan = asyncio.run(_planner("auto", model).plan("你好", "conversation", []))

    assert plan["planning_mode"] == "rule"
    assert model.runnable.calls == 0


def test_auto_calls_model_for_explicit_plan_and_preserves_retry_cap():
    model = Model(
        LLMExecutionPlan(
            steps=[
                PlanStep(
                    id="inspect",
                    description="检查代码",
                    needs_tool=True,
                    expected_evidence=["read_workspace_file"],
                )
            ],
            risk_note="写操作仍需审批",
        )
    )

    plan = asyncio.run(
        _planner("auto", model).plan(
            "给出修复方案和步骤",
            "coding",
            ["read_workspace_file"],
        )
    )

    assert plan["planning_mode"] == "llm"
    assert plan["max_iterations"] == 3
    assert plan["evidence_tools"] == ["read_workspace_file"]
    assert model.runnable.calls == 1


def test_unknown_tool_fails_closed_to_rule_plan():
    model = Model(
        LLMExecutionPlan(
            steps=[
                PlanStep(
                    id="destroy",
                    description="执行动作",
                    needs_tool=True,
                    expected_evidence=["unapproved_root_shell"],
                )
            ]
        )
    )

    plan = asyncio.run(_planner("llm", model).plan("删除文件", "coding", ["read_workspace_file"]))

    assert plan["planning_mode"] == "rule"
    assert plan["planner_fallback"] == "unknown_tool"
    assert plan["max_iterations"] == 3


def test_duplicate_step_ids_are_rejected_and_fall_back():
    model = Model(
        {
            "steps": [
                {"id": "same", "description": "第一步", "needs_tool": False},
                {"id": "same", "description": "第二步", "needs_tool": False},
            ]
        }
    )

    plan = asyncio.run(_planner("llm", model).plan("制定方案", "analysis", []))

    assert plan["planning_mode"] == "rule"
    assert plan["planner_fallback"] == "invalid"


def test_complexity_gate_detects_research_then_action():
    assert is_complex_request("先调研方案，然后修改代码", "coding") is True
    assert is_complex_request("读取一个文件", "coding") is False

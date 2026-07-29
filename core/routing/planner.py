"""Complexity-gated structured planning with deterministic fallback."""

from __future__ import annotations

import json
from typing import Literal

from langchain_core.language_models.chat_models import BaseChatModel
from pydantic import BaseModel, Field, model_validator

from core.safety.autonomy import ACTION_MARKERS, build_execution_plan
from core.structured import ainvoke_structured
from usage.manager import UsageManager


class PlanStep(BaseModel):
    id: str = Field(min_length=1, max_length=40)
    description: str = Field(min_length=1, max_length=120)
    needs_tool: bool
    expected_evidence: list[str] = Field(default_factory=list, max_length=4)


class LLMExecutionPlan(BaseModel):
    steps: list[PlanStep] = Field(min_length=1, max_length=6)
    risk_note: str = Field(default="", max_length=200)

    @model_validator(mode="after")
    def unique_step_ids(self) -> LLMExecutionPlan:
        identifiers = [step.id for step in self.steps]
        if len(identifiers) != len(set(identifiers)):
            raise ValueError("plan step ids must be unique")
        return self


def is_complex_request(request: str, task_type: str) -> bool:
    """Conservatively decide whether another model call can add planning value."""
    normalized = request.casefold()
    explicit_plan = any(marker in normalized for marker in ("方案", "步骤", "计划", "路线图"))
    research_then_act = any(marker in normalized for marker in ("研究", "调研", "搜索")) and any(
        marker in normalized for marker in ACTION_MARKERS
    )
    multiple_deliverables = any(
        marker in normalized for marker in ("并且", "同时", "以及", "分别")
    ) and task_type in {"coding", "automation", "research", "analysis"}
    multiple_tools = (
        sum(marker in normalized for marker in ("读取", "修改", "运行", "测试", "搜索", "部署"))
        >= 2
    )
    return explicit_plan or research_then_act or multiple_deliverables or multiple_tools


class AdaptivePlanner:
    """Use a strict LLM plan only where complexity justifies its cost."""

    def __init__(
        self,
        *,
        mode: Literal["rule", "auto", "llm"],
        decision_model: BaseChatModel | None,
        timeout_seconds: float,
        usage: UsageManager | None,
        usage_provider: str,
    ) -> None:
        self.mode = mode
        self.decision_model = decision_model
        self.timeout_seconds = timeout_seconds
        self.usage = usage
        self.usage_provider = usage_provider

    async def plan(
        self,
        request: str,
        task_type: str,
        available_tools: list[str],
    ) -> dict:
        fallback = build_execution_plan(request, task_type)
        should_call = self.mode == "llm" or (
            self.mode == "auto" and is_complex_request(request, task_type)
        )
        if not should_call or self.decision_model is None:
            return {**fallback, "planning_mode": "rule"}
        result = await ainvoke_structured(
            self.decision_model,
            LLMExecutionPlan,
            system=(
                "Create a short execution plan. expected_evidence may contain only tool "
                "names supplied by the application. Destructive intent never grants approval."
            ),
            user=json.dumps(
                {
                    "request": request,
                    "task_type": task_type,
                    "available_tools": available_tools,
                },
                ensure_ascii=False,
            ),
            usage=self.usage,
            usage_provider=self.usage_provider,
            usage_kind="planner_decision",
            timeout_seconds=self.timeout_seconds,
        )
        if result is None:
            return {**fallback, "planning_mode": "rule", "planner_fallback": "invalid"}
        evidence = list(
            dict.fromkeys(tool for step in result.steps for tool in step.expected_evidence)
        )
        if any(tool not in available_tools for tool in evidence):
            return {
                **fallback,
                "planning_mode": "rule",
                "planner_fallback": "unknown_tool",
            }
        return {
            "goal": request,
            "steps": [step.description for step in result.steps],
            "requires_tools": any(step.needs_tool for step in result.steps),
            "evidence_tools": evidence,
            "max_iterations": 3,
            "risk_note": result.risk_note,
            "planning_mode": "llm",
        }

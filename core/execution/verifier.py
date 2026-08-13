"""Hard verification invariants plus an optional bounded model judge."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Literal

from langchain_core.language_models.chat_models import BaseChatModel
from pydantic import BaseModel, Field

from core.safety.autonomy import verify_execution
from core.structured import ainvoke_structured
from usage.manager import UsageManager

_SECRET_PATTERN = re.compile(
    r"(?:sk|fk)-[A-Za-z0-9_-]{12,}|"
    r"(?:api[_-]?key|token|password)\s*[:=]\s*\S+",
    re.IGNORECASE,
)


class LLMVerificationVerdict(BaseModel):
    """A model opinion that remains subordinate to code invariants."""

    status: Literal["complete", "retry", "incomplete"]
    reason: str = Field(min_length=1, max_length=240)
    confidence: float = Field(ge=0.0, le=1.0)


def _decision(status: str, reason: str, retry: bool) -> dict:
    return {"status": status, "reason": reason, "retry": retry}


def enforce_verification_invariants(
    plan: dict,
    result: dict,
    iteration: int,
) -> dict | None:
    """Return a mandatory decision, or None when softer judgment is allowed."""
    maximum = int(plan.get("max_iterations", 1))
    trace = list(result.get("tool_trace") or [])
    denied = [item for item in trace if item.get("approval") in {"denied", "timeout", "cancelled"}]
    if denied:
        return _decision(
            "incomplete",
            "高风险工具未获批准，不能将任务标记为完成",
            False,
        )

    required_artifacts = [Path(item) for item in plan.get("required_artifacts") or []]
    missing_artifacts = [str(path) for path in required_artifacts if not path.is_file()]
    if missing_artifacts:
        if iteration < maximum:
            return _decision("retry", "计划声明的交付文件尚不存在", True)
        return _decision("incomplete", "达到尝试上限且交付文件仍不存在", False)

    if result.get("mode") == "local":
        return None

    successful = [item for item in trace if item.get("success")]
    if plan.get("requires_tools") and not successful:
        if iteration < maximum:
            return _decision("retry", "任务要求工具证据，但没有成功工具记录", True)
        return _decision("incomplete", "达到尝试上限且仍无成功工具证据", False)

    failures = [item for item in trace if not item.get("success")]
    if failures:
        if iteration < maximum:
            return _decision("retry", "存在失败工具记录，需要修正后重试", True)
        return _decision("incomplete", "达到尝试上限且工具仍失败", False)
    return None


def _is_complex(plan: dict) -> bool:
    return plan.get("planning_mode") == "llm" or len(plan.get("steps") or []) > 4


def _safe_judge_input(plan: dict, result: dict, iteration: int) -> str:
    trace = [
        {
            "name": str(item.get("name", ""))[:100],
            "success": bool(item.get("success")),
            "approval": str(item.get("approval", ""))[:30],
            "risk_level": str(item.get("risk_level", ""))[:30],
            "summary": _SECRET_PATTERN.sub("[REDACTED]", str(item.get("summary", ""))[:200]),
        }
        for item in (result.get("tool_trace") or [])
    ]
    return json.dumps(
        {
            "goal": _SECRET_PATTERN.sub("[REDACTED]", str(plan.get("goal", ""))[:1000]),
            "steps": [
                _SECRET_PATTERN.sub("[REDACTED]", str(step)[:120])
                for step in (plan.get("steps") or [])[:6]
            ],
            "result": _SECRET_PATTERN.sub("[REDACTED]", str(result.get("result", ""))[:2000]),
            "tool_evidence": trace,
            "iteration": iteration,
            "max_iterations": int(plan.get("max_iterations", 1)),
        },
        ensure_ascii=False,
    )


class AdaptiveVerifier:
    """Run hard guards, deterministic verification, then an optional model judge."""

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

    async def verify(
        self,
        plan: dict,
        result: dict,
        iteration: int,
        *,
        decision_model: BaseChatModel | None = None,
    ) -> dict:
        mandatory = enforce_verification_invariants(plan, result, iteration)
        if mandatory is not None:
            return {**mandatory, "verification_mode": "invariant"}

        rule = verify_execution(plan, result, iteration)
        should_judge = (
            rule["status"] == "complete"
            and self.mode != "rule"
            and (decision_model or self.decision_model) is not None
            and (self.mode == "llm" or _is_complex(plan))
        )
        if not should_judge:
            return {**rule, "verification_mode": "rule"}

        verdict = await ainvoke_structured(
            decision_model or self.decision_model,
            LLMVerificationVerdict,
            system=(
                "Judge whether the supplied result substantively completes the plan. "
                "You may request retry, but code-owned evidence and iteration limits win."
            ),
            user=_safe_judge_input(plan, result, iteration),
            usage=self.usage,
            usage_provider=self.usage_provider,
            usage_kind="verifier_decision",
            timeout_seconds=self.timeout_seconds,
            usage_outcome=lambda verdict: verdict.status if verdict is not None else None,
            usage_extra={"model_tier": "fast", "task_type": "verification"},
        )
        if verdict is None:
            return {
                **rule,
                "verification_mode": "rule",
                "verifier_fallback": "invalid",
            }

        maximum = int(plan.get("max_iterations", 1))
        if verdict.status == "retry" and iteration >= maximum:
            selected = _decision(
                "incomplete",
                "LLM 建议重试，但已达到最大尝试次数",
                False,
            )
        else:
            selected = _decision(
                verdict.status,
                verdict.reason,
                verdict.status == "retry",
            )
        return {
            **selected,
            "verification_mode": "llm",
            "rule_verdict": rule,
            "llm_verdict": verdict.model_dump(),
            "verdict_conflict": verdict.status != rule["status"],
        }

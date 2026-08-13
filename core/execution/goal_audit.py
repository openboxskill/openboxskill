"""Evidence-grounded completion decisions for durable Goals."""

from __future__ import annotations

import hashlib
import json
from typing import Any, Literal

from langchain_core.language_models.chat_models import BaseChatModel
from pydantic import BaseModel, Field

from core.safety.trust import redact_data
from core.structured import ainvoke_structured
from usage.manager import UsageManager


class CriterionEvidence(BaseModel):
    criterion_index: int = Field(ge=0, le=19)
    evidence_indices: list[int] = Field(default_factory=list, max_length=20)


class GoalAuditClaim(BaseModel):
    decision: Literal["complete", "continue", "blocked"]
    reason: str = Field(min_length=1, max_length=2_000)
    criteria: list[CriterionEvidence] = Field(default_factory=list, max_length=20)
    needs_user_or_external_state: bool = False


class GoalCompletionAuditor:
    """Let a model propose a decision, then enforce deterministic proof rules."""

    def __init__(
        self,
        model: BaseChatModel | None,
        *,
        usage: UsageManager | None,
        usage_provider: str,
        timeout_seconds: float,
    ) -> None:
        self.model = model
        self.usage = usage
        self.usage_provider = usage_provider
        self.timeout_seconds = timeout_seconds

    async def assess(
        self,
        goal: dict[str, Any],
        final_result: dict[str, Any],
        verification: dict[str, Any],
        prior_evidence: list[dict[str, Any]],
    ) -> dict[str, Any]:
        evidence = [
            dict(item)
            for item in [
                *prior_evidence,
                *(final_result.get("evidence") or []),
            ]
            if isinstance(item, dict) and item
        ][-100:]
        progress_sha256 = self.progress_fingerprint(final_result, verification)
        fallback = self._fallback(final_result, verification, progress_sha256)
        if self.model is None:
            return {**fallback, "evidence": evidence}
        claim = await ainvoke_structured(
            self.model,
            GoalAuditClaim,
            system=(
                "你是长期目标完成审计器。只能依据给出的结构化证据逐条核验成功标准。"
                "回复 complete 时，每条标准都必须引用至少一个 evidence 索引；"
                "不能把助手措辞、计划或承诺当成完成证据。需要用户输入、凭证或外部状态变化"
                "才可 blocked；仍有可自主推进的工作必须 continue。"
            ),
            user=json.dumps(
                {
                    "objective": goal.get("objective"),
                    "success_criteria": goal.get("success_criteria") or [],
                    "constraints": goal.get("constraints") or [],
                    "verification": redact_data(verification),
                    "run_status": final_result.get("status"),
                    "evidence": [redact_data(item) for item in evidence],
                },
                ensure_ascii=False,
            ),
            usage=self.usage,
            usage_provider=self.usage_provider,
            usage_kind="goal_completion_audit",
            timeout_seconds=self.timeout_seconds,
            usage_outcome=lambda claim: claim.decision if claim is not None else None,
            usage_extra={"model_tier": "fast", "task_type": "goal_audit"},
        )
        if claim is None:
            return {**fallback, "evidence": evidence}
        decision = self._validate_claim(
            claim,
            criteria_count=len(goal.get("success_criteria") or []),
            evidence_count=len(evidence),
            verification=verification,
        )
        return {
            "decision": decision,
            "reason": claim.reason,
            "criterion_evidence": {
                str(item.criterion_index): list(item.evidence_indices)
                for item in claim.criteria
            },
            "progress_sha256": progress_sha256,
            "evidence": evidence,
            "source": "model_validated",
        }

    @staticmethod
    def progress_fingerprint(
        final_result: dict[str, Any],
        verification: dict[str, Any],
    ) -> str:
        facts = {
            "status": final_result.get("status"),
            "evidence": final_result.get("evidence") or [],
            "verification_status": verification.get("status"),
            "verification_reason": verification.get("reason"),
        }
        canonical = json.dumps(
            redact_data(facts), ensure_ascii=False, sort_keys=True, separators=(",", ":")
        )
        return hashlib.sha256(canonical.encode()).hexdigest()

    @staticmethod
    def _fallback(
        final_result: dict[str, Any],
        verification: dict[str, Any],
        progress_sha256: str,
    ) -> dict[str, Any]:
        incomplete = (
            final_result.get("status") == "incomplete"
            or verification.get("status") == "incomplete"
        )
        reason = str(verification.get("reason") or "").strip()
        return {
            "decision": "blocked" if incomplete and reason else "continue",
            "reason": reason or "尚无足够证据证明全部成功标准完成",
            "criterion_evidence": {},
            "progress_sha256": progress_sha256,
            "source": "deterministic_fallback",
        }

    @staticmethod
    def _validate_claim(
        claim: GoalAuditClaim,
        *,
        criteria_count: int,
        evidence_count: int,
        verification: dict[str, Any],
    ) -> Literal["complete", "continue", "blocked"]:
        if claim.decision == "blocked":
            return "blocked" if claim.needs_user_or_external_state else "continue"
        if claim.decision != "complete":
            return "continue"
        if verification.get("status") != "complete" or evidence_count == 0:
            return "continue"
        mapping = {item.criterion_index: item.evidence_indices for item in claim.criteria}
        if set(mapping) != set(range(criteria_count)):
            return "continue"
        if any(
            not indices
            or any(index < 0 or index >= evidence_count for index in indices)
            for indices in mapping.values()
        ):
            return "continue"
        return "complete"

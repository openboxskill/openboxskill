"""Per-run model selection with quality safeguards and auditable reasons."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Literal

ModelRoutingMode = Literal["quality", "balanced", "performance"]
ModelTier = Literal["primary", "fast"]


@dataclass(frozen=True, slots=True)
class ModelSelection:
    """One explainable model-tier decision for a live execution."""

    policy: ModelRoutingMode
    tier: ModelTier
    model: str
    provider: str
    reason_code: str
    protected: bool
    context_ratio: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class TaskModelRouter:
    """Choose speed only when doing so cannot weaken an autonomous run."""

    def __init__(
        self,
        *,
        mode: ModelRoutingMode,
        provider: str,
        primary_model: str,
        fast_model: str,
        long_context_ratio: float = 0.65,
    ) -> None:
        self.mode = mode
        self.provider = provider
        self.primary_model = primary_model
        self.fast_model = fast_model
        self.long_context_ratio = min(1.0, max(0.1, long_context_ratio))

    def select(
        self,
        *,
        task_type: str,
        collaboration_mode: str,
        context_stats: dict[str, Any] | None,
        active_goal: bool,
        iteration: int,
        retry: bool,
        plan: dict[str, Any] | None,
    ) -> ModelSelection:
        stats = context_stats or {}
        budget = max(1, int(stats.get("budget") or 1))
        ratio = min(1.0, max(0.0, int(stats.get("used") or 0) / budget))
        reason = self._primary_reason(
            task_type=task_type,
            collaboration_mode=collaboration_mode,
            context_ratio=ratio,
            context_truncated=bool(stats.get("truncated")),
            active_goal=active_goal,
            iteration=iteration,
            retry=retry,
            plan=plan or {},
        )
        if reason:
            return self._selection("primary", reason, True, ratio)
        if self.mode == "quality":
            return self._selection("primary", "quality_policy", False, ratio)
        if self.provider != "qwen" or self.fast_model == self.primary_model:
            return self._selection("primary", "fast_model_unavailable", False, ratio)
        if self.mode == "balanced" and task_type not in {"conversation", "writing"}:
            return self._selection("primary", "balanced_complex_task", False, ratio)
        return self._selection("fast", f"{self.mode}_eligible", False, ratio)

    def _primary_reason(
        self,
        *,
        task_type: str,
        collaboration_mode: str,
        context_ratio: float,
        context_truncated: bool,
        active_goal: bool,
        iteration: int,
        retry: bool,
        plan: dict[str, Any],
    ) -> str:
        if active_goal:
            return "active_goal_quality_guard"
        if retry or iteration > 1:
            return "verification_retry_quality_guard"
        if context_truncated or context_ratio >= self.long_context_ratio:
            return "long_context_quality_guard"
        if task_type in {"coding", "automation"}:
            return "write_or_execution_quality_guard"
        if collaboration_mode == "build" and bool(plan.get("requires_tools")):
            return "tool_execution_quality_guard"
        return ""

    def _selection(
        self,
        tier: ModelTier,
        reason: str,
        protected: bool,
        ratio: float,
    ) -> ModelSelection:
        return ModelSelection(
            policy=self.mode,
            tier=tier,
            model=self.primary_model if tier == "primary" else self.fast_model,
            provider=self.provider,
            reason_code=reason,
            protected=protected,
            context_ratio=round(ratio, 4),
        )

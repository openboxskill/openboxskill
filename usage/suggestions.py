"""Preview-only routing suggestions derived from real usage windows."""

from __future__ import annotations

from typing import Any

MIN_SUGGESTION_SAMPLES = 30
SUGGESTION_WINDOW = "7d"

ALLOWED_SUGGESTION_KINDS = frozenset({"routing_mode", "long_context_ratio"})

PROTECTION_STATEMENT = (
    "强制 MAX 保护规则（编码/自动化任务、写/执行工具、活动 Goal、验证重试、"
    "长/截断上下文锁定主模型）不受本建议影响；建议引擎不会修改、削弱或绕过"
    "这些规则，只预览 routing_mode 或 long_context_ratio 的取值，绝不自动应用。"
)

_MIN_GROUP_CALLS = 10
_FAST_FAILURE_RATE = 0.10
_VERIFIER_RETRY_RATE = 0.25
_HEALTHY_FAILURE_RATE = 0.05
_LONG_CONTEXT_SHARE = 0.50


def _suggestion(
    *,
    suggestion_id: str,
    kind: str,
    current: Any,
    proposed: Any,
    window: str,
    sample_size: int,
    basis: dict[str, Any],
    estimated_impact: str,
) -> dict[str, Any]:
    return {
        "id": suggestion_id,
        "kind": kind,
        "current": current,
        "proposed": proposed,
        "window": window,
        "sample_size": sample_size,
        "basis": basis,
        "estimated_impact": estimated_impact,
        "protection": PROTECTION_STATEMENT,
        "auto_apply": False,
    }


def build_suggestions(
    stats: dict[str, Any],
    *,
    current_policy: str,
    current_long_context_ratio: float,
    min_samples: int = MIN_SUGGESTION_SAMPLES,
    window: str = SUGGESTION_WINDOW,
) -> dict[str, Any]:
    """Produce preview suggestions only when one window has enough samples."""
    windows = stats.get("windows") or {}
    selected = windows.get(window)
    if selected is None:
        return {
            "status": "unavailable",
            "reason": f"窗口 {window} 不存在",
            "window": window,
            "sample_size": 0,
            "suggestions": [],
        }
    sample_size = int(selected.get("model_calls") or 0)
    base = {
        "window": window,
        "sample_size": sample_size,
        "min_samples": min_samples,
    }
    if sample_size < min_samples:
        return {
            "status": "unavailable",
            "reason": (
                f"最近 {window} 窗口只有 {sample_size} 次模型调用，"
                f"低于建议门槛 {min_samples} 次，数据不足以给出可靠建议"
            ),
            **base,
            "suggestions": [],
        }

    total = selected.get("total") or {}
    by_tier = selected.get("by_tier") or {}
    outcomes = selected.get("outcomes") or {}
    by_bucket = selected.get("by_context_bucket") or {}
    suggestions: list[dict[str, Any]] = []

    fast = by_tier.get("fast")
    if (
        current_policy != "quality"
        and fast
        and fast["calls"] >= _MIN_GROUP_CALLS
        and fast["failure_rate"] >= _FAST_FAILURE_RATE
    ):
        suggestions.append(
            _suggestion(
                suggestion_id="fast_tier_failures",
                kind="routing_mode",
                current=current_policy,
                proposed="quality",
                window=window,
                sample_size=sample_size,
                basis={
                    "fast_tier_calls": fast["calls"],
                    "fast_tier_failure_rate": fast["failure_rate"],
                    "threshold": _FAST_FAILURE_RATE,
                },
                estimated_impact=(
                    f"fast 层 {fast['calls']} 次调用失败率 "
                    f"{fast['failure_rate']:.0%}；切换 quality 后简单任务也走主模型，"
                    "预计失败率下降，短任务延迟和成本上升"
                ),
            )
        )

    verifier = outcomes.get("verifier_decision")
    if (
        current_policy != "quality"
        and verifier
        and verifier["total"] >= _MIN_GROUP_CALLS
        and verifier.get("retry_rate", 0.0) >= _VERIFIER_RETRY_RATE
    ):
        suggestions.append(
            _suggestion(
                suggestion_id="verifier_retry_rate",
                kind="routing_mode",
                current=current_policy,
                proposed="quality",
                window=window,
                sample_size=sample_size,
                basis={
                    "verifier_decisions": verifier["total"],
                    "retry_rate": verifier["retry_rate"],
                    "threshold": _VERIFIER_RETRY_RATE,
                },
                estimated_impact=(
                    f"验证器 {verifier['total']} 次判定中 retry 率 "
                    f"{verifier['retry_rate']:.0%}；切换 quality 让执行产出更稳定，"
                    "预计重试轮次减少，整体耗时可能下降"
                ),
            )
        )

    if (
        current_policy == "quality"
        and total.get("calls", 0) >= min_samples
        and total.get("failure_rate", 0.0) <= _HEALTHY_FAILURE_RATE
        and "fast" not in by_tier
    ):
        suggestions.append(
            _suggestion(
                suggestion_id="quality_headroom",
                kind="routing_mode",
                current=current_policy,
                proposed="balanced",
                window=window,
                sample_size=sample_size,
                basis={
                    "overall_failure_rate": total.get("failure_rate", 0.0),
                    "primary_p95_ms": total.get("duration_p95_ms", 0),
                    "threshold": _HEALTHY_FAILURE_RATE,
                },
                estimated_impact=(
                    f"当前 quality 策略下失败率仅 {total.get('failure_rate', 0.0):.0%}，"
                    f"P95 延迟 {total.get('duration_p95_ms', 0)}ms；切换 balanced 后"
                    "短对话/写作走快速模型，预计 P95 延迟下降，受保护任务不受影响"
                ),
            )
        )

    bucketed_calls = sum(group["calls"] for group in by_bucket.values())
    long_calls = sum(
        by_bucket.get(name, {}).get("calls", 0) for name in ("long", "truncated")
    )
    long_share = long_calls / bucketed_calls if bucketed_calls else 0.0
    if (
        bucketed_calls >= _MIN_GROUP_CALLS
        and long_share >= _LONG_CONTEXT_SHARE
        and total.get("failure_rate", 0.0) <= _HEALTHY_FAILURE_RATE
        and current_long_context_ratio < 1.0
    ):
        proposed_ratio = round(min(1.0, current_long_context_ratio + 0.1), 2)
        suggestions.append(
            _suggestion(
                suggestion_id="long_context_threshold",
                kind="long_context_ratio",
                current=current_long_context_ratio,
                proposed=proposed_ratio,
                window=window,
                sample_size=sample_size,
                basis={
                    "bucketed_calls": bucketed_calls,
                    "long_context_share": round(long_share, 4),
                    "overall_failure_rate": total.get("failure_rate", 0.0),
                    "threshold": _LONG_CONTEXT_SHARE,
                },
                estimated_impact=(
                    f"长/截断上下文占 {long_share:.0%} 且失败率 "
                    f"{total.get('failure_rate', 0.0):.0%} 偏低；阈值上调到 "
                    f"{proposed_ratio} 可减少强制主模型升级，预计延迟下降，"
                    "截断上下文仍然锁定主模型"
                ),
            )
        )

    return {
        "status": "ok",
        "reason": "no_action_needed" if not suggestions else "suggestions_available",
        **base,
        "suggestions": suggestions,
    }

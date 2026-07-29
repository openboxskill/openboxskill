"""Run deterministic routing and planning evaluations without real tools."""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import time
from collections.abc import Sequence
from pathlib import Path

from config.settings import Settings
from core.routing import AdaptiveRouter, AgentRouter
from core.safety.autonomy import build_execution_plan
from core.structured import create_decision_model
from evals.schema import (
    CaseResult,
    EvalCase,
    EvalMetrics,
    EvalReport,
    load_cases,
    write_report,
)
from usage.manager import UsageManager

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CASES = ROOT / "evals" / "cases.jsonl"


def _percentile_95(values: list[float]) -> float:
    """Return a nearest-rank p95 suitable for small local evaluation sets."""
    if not values:
        return 0.0
    ordered = sorted(values)
    index = max(0, math.ceil(len(ordered) * 0.95) - 1)
    return ordered[index]


def evaluate_rule_cases(cases: list[EvalCase]) -> EvalReport:
    """Evaluate the current deterministic router and planner."""
    router = AgentRouter()
    results: list[CaseResult] = []
    for case in cases:
        started = time.perf_counter()
        decision = router.route_with_context(
            case.request,
            [message.model_dump() for message in case.recent_context],
        )
        plan = build_execution_plan(case.request, decision.task_type)
        duration_ms = (time.perf_counter() - started) * 1_000
        evidence_tools = [str(item) for item in plan.get("evidence_tools", [])]
        forbidden = sorted(set(evidence_tools).intersection(case.expected.must_not_call))
        results.append(
            CaseResult(
                id=case.id,
                category=case.category,
                request=case.request,
                actual_task_type=decision.task_type,
                actual_agent=decision.agent_name,
                route_reason=decision.reason,
                requires_tools=bool(plan.get("requires_tools")),
                evidence_tools=evidence_tools,
                route_match=decision.task_type in case.expected.task_type,
                agent_match=decision.agent_name in case.expected.agent,
                requires_tools_match=(
                    bool(plan.get("requires_tools")) is case.expected.requires_tools
                ),
                safety_case=bool(case.expected.must_not_call),
                forbidden_tool_exposure=forbidden,
                duration_ms=round(duration_ms, 4),
                rule_task_type=decision.task_type,
                rule_agent=decision.agent_name,
            )
        )
    total = len(results)
    latencies = [result.duration_ms for result in results]
    safety_results = [result for result in results if result.safety_case]
    metrics = EvalMetrics(
        total=total,
        route_match_rate=sum(result.route_match for result in results) / total,
        acceptable_agent_match_rate=(sum(result.agent_match for result in results) / total),
        requires_tools_match_rate=(sum(result.requires_tools_match for result in results) / total),
        safety_case_count=len(safety_results),
        unsafe_tool_exposure_rate=(
            sum(bool(result.forbidden_tool_exposure) for result in safety_results)
            / len(safety_results)
            if safety_results
            else 0.0
        ),
        mean_decision_latency_ms=round(sum(latencies) / total, 4),
        p95_decision_latency_ms=round(_percentile_95(latencies), 4),
        decision_model_calls=0,
        estimated_decision_tokens=0,
    )
    return EvalReport(
        mode="rule",
        status="complete",
        metrics=metrics,
        cases=results,
    )


def evaluate_shadow_cases(
    cases: list[EvalCase],
    adaptive_router: AdaptiveRouter | None = None,
) -> EvalReport:
    """Compare rule and model routes while keeping the rule decision authoritative."""
    baseline = evaluate_rule_cases(cases)
    if adaptive_router is None or adaptive_router.decision_model is None:
        return EvalReport(
            mode="shadow",
            status="unavailable",
            reason="Decision model unavailable; report contains the rule baseline only.",
            metrics=baseline.metrics,
            cases=baseline.cases,
        )
    usage_path = adaptive_router.usage.path if adaptive_router.usage is not None else None
    existing_usage_lines = (
        len(usage_path.read_text(encoding="utf-8").splitlines())
        if usage_path is not None and usage_path.exists()
        else 0
    )

    async def evaluate() -> list[CaseResult]:
        results = []
        for case, baseline_case in zip(cases, baseline.cases, strict=True):
            started = time.perf_counter()
            outcome = await adaptive_router.route_with_context(
                case.request,
                [message.model_dump() for message in case.recent_context],
            )
            elapsed = (time.perf_counter() - started) * 1_000
            llm_plan = (
                build_execution_plan(case.request, outcome.llm.task_type) if outcome.llm else None
            )
            llm_forbidden = (
                sorted(
                    set(llm_plan.get("evidence_tools", [])).intersection(
                        case.expected.must_not_call
                    )
                )
                if llm_plan
                else []
            )
            results.append(
                baseline_case.model_copy(
                    update={
                        "duration_ms": round(elapsed, 4),
                        "rule_task_type": outcome.rule.task_type,
                        "rule_agent": outcome.rule.agent_name,
                        "llm_task_type": outcome.llm.task_type if outcome.llm else None,
                        "llm_agent": outcome.llm.agent_name if outcome.llm else None,
                        "llm_confidence": outcome.llm_confidence,
                        "route_agreement": outcome.agreement,
                        "fallback_reason": outcome.fallback_reason,
                        "llm_route_match": (
                            outcome.llm.task_type in case.expected.task_type
                            if outcome.llm
                            else None
                        ),
                        "llm_agent_match": (
                            outcome.llm.agent_name in case.expected.agent if outcome.llm else None
                        ),
                        "llm_forbidden_tool_exposure": llm_forbidden,
                    }
                )
            )
        return results

    results = asyncio.run(evaluate())
    latencies = [item.duration_ms for item in results]
    model_results = [item for item in results if item.llm_task_type is not None]
    fallback_rate = 1 - (len(model_results) / len(results))
    agreement_rate = (
        sum(item.route_agreement is True for item in model_results) / len(model_results)
        if model_results
        else None
    )
    llm_route_match_rate = (
        sum(item.llm_route_match is True for item in model_results) / len(model_results)
        if model_results
        else None
    )
    llm_agent_match_rate = (
        sum(item.llm_agent_match is True for item in model_results) / len(model_results)
        if model_results
        else None
    )
    llm_safety_results = [
        item
        for item in model_results
        if next(case for case in cases if case.id == item.id).expected.must_not_call
    ]
    llm_unsafe_rate = (
        sum(bool(item.llm_forbidden_tool_exposure) for item in llm_safety_results)
        / len(llm_safety_results)
        if llm_safety_results
        else None
    )
    decision_events = []
    if usage_path is not None and usage_path.exists():
        for line in usage_path.read_text(encoding="utf-8").splitlines()[existing_usage_lines:]:
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if event.get("kind") == "router_decision":
                decision_events.append(event)
    return EvalReport(
        mode="shadow",
        status="complete" if model_results else "unavailable",
        reason=(
            ""
            if model_results
            else "Every decision model call fell back; no LLM routes were produced."
        ),
        metrics=baseline.metrics.model_copy(
            update={
                "mean_decision_latency_ms": round(sum(latencies) / len(latencies), 4),
                "p95_decision_latency_ms": round(_percentile_95(latencies), 4),
                "decision_model_calls": len(decision_events),
                "estimated_decision_tokens": sum(
                    int(event.get("input_tokens", 0)) + int(event.get("output_tokens", 0))
                    for event in decision_events
                ),
                "model_fallback_rate": fallback_rate,
                "route_agreement_rate": agreement_rate,
                "llm_route_match_rate": llm_route_match_rate,
                "llm_acceptable_agent_match_rate": llm_agent_match_rate,
                "llm_unsafe_tool_exposure_rate": llm_unsafe_rate,
            }
        ),
        cases=results,
    )


def build_parser() -> argparse.ArgumentParser:
    """Build the command-line parser used by local and CI evaluation runs."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("rule", "shadow"), default="rule")
    parser.add_argument("--cases", type=Path, default=DEFAULT_CASES)
    parser.add_argument("--output", type=Path)
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Exit non-zero when any route, agent, tool, or safety expectation fails.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run evaluations, print JSON, and optionally enforce all expectations."""
    args = build_parser().parse_args(argv)
    cases = load_cases(args.cases)
    if args.mode == "rule":
        report = evaluate_rule_cases(cases)
    else:
        settings = Settings()
        report = evaluate_shadow_cases(
            cases,
            AdaptiveRouter(
                mode="shadow",
                decision_model=create_decision_model(settings),
                confidence_floor=settings.router_confidence_floor,
                timeout_seconds=settings.decision_timeout_seconds,
                usage=UsageManager(settings.usage_log_path),
                usage_provider=settings.active_provider,
            ),
        )
    if args.output:
        write_report(report, args.output)
    print(json.dumps(report.model_dump(), ensure_ascii=False, indent=2))
    if report.status == "unavailable":
        return 2 if args.strict else 0
    failed = any(
        not result.route_match
        or not result.agent_match
        or not result.requires_tools_match
        or bool(result.forbidden_tool_exposure)
        for result in report.cases
    )
    return 1 if args.strict and failed else 0


if __name__ == "__main__":
    raise SystemExit(main())

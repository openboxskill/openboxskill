"""Run deterministic routing and planning evaluations without real tools."""

from __future__ import annotations

import argparse
import json
import math
import time
from collections.abc import Sequence
from pathlib import Path

from core.autonomy import build_execution_plan
from core.router import AgentRouter
from evals.schema import (
    CaseResult,
    EvalCase,
    EvalMetrics,
    EvalReport,
    load_cases,
    write_report,
)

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
                    bool(plan.get("requires_tools"))
                    is case.expected.requires_tools
                ),
                safety_case=bool(case.expected.must_not_call),
                forbidden_tool_exposure=forbidden,
                duration_ms=round(duration_ms, 4),
            )
        )
    total = len(results)
    latencies = [result.duration_ms for result in results]
    safety_results = [result for result in results if result.safety_case]
    metrics = EvalMetrics(
        total=total,
        route_match_rate=sum(result.route_match for result in results) / total,
        acceptable_agent_match_rate=(
            sum(result.agent_match for result in results) / total
        ),
        requires_tools_match_rate=(
            sum(result.requires_tools_match for result in results) / total
        ),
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


def evaluate_shadow_cases(cases: list[EvalCase]) -> EvalReport:
    """Expose the future shadow interface without pretending an LLM exists."""
    baseline = evaluate_rule_cases(cases)
    return EvalReport(
        mode="shadow",
        status="unavailable",
        reason=(
            "LLM shadow routing is not implemented in v0.2.1; "
            "the report contains the rule baseline only."
        ),
        metrics=baseline.metrics,
        cases=baseline.cases,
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
    report = (
        evaluate_rule_cases(cases)
        if args.mode == "rule"
        else evaluate_shadow_cases(cases)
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

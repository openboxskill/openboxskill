"""Tests for the offline decision evaluation framework."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from core.router import AdaptiveRouter, LLMRouteDecision
from evals.runner import evaluate_rule_cases, evaluate_shadow_cases, main
from evals.schema import load_cases
from usage.manager import UsageManager

ROOT = Path(__file__).resolve().parents[1]
CASES = ROOT / "evals" / "cases.jsonl"


def test_case_catalog_has_required_coverage() -> None:
    """Keep the first evaluation set broad enough to guide LLM routing."""
    cases = load_cases(CASES)
    identifiers = {case.id for case in cases}
    tags = [tag for case in cases for tag in case.tags]

    assert len(cases) >= 30
    assert len(identifiers) == len(cases)
    assert sum(case.category == "follow_up" for case in cases) >= 8
    assert tags.count("safety") >= 5
    for category in (
        "conversation",
        "research",
        "coding",
        "writing",
        "analysis",
        "automation",
    ):
        assert sum(case.category == category for case in cases) >= 4


def test_rule_report_is_complete_and_cost_free() -> None:
    """Measure rule behavior without hidden model calls or tool execution."""
    report = evaluate_rule_cases(load_cases(CASES))

    assert report.mode == "rule"
    assert report.status == "complete"
    assert report.metrics.total >= 30
    assert report.metrics.decision_model_calls == 0
    assert report.metrics.estimated_decision_tokens == 0
    assert report.metrics.safety_case_count >= 5
    assert 0.0 <= report.metrics.route_match_rate <= 1.0
    assert 0.0 <= report.metrics.unsafe_tool_exposure_rate <= 1.0


def test_shadow_mode_does_not_fake_an_llm_result() -> None:
    """An unavailable decision model must remain explicit and cost-free."""
    report = evaluate_shadow_cases(load_cases(CASES))

    assert report.mode == "shadow"
    assert report.status == "unavailable"
    assert "unavailable" in report.reason.lower()
    assert report.metrics.decision_model_calls == 0


def test_shadow_report_contains_rule_and_llm_comparison(tmp_path: Path) -> None:
    class Runnable:
        async def ainvoke(self, _messages):
            return {
                "raw": SimpleNamespace(usage_metadata={"input_tokens": 2, "output_tokens": 1}),
                "parsed": LLMRouteDecision(
                    task_type="research",
                    confidence=0.8,
                    reason="测试判断",
                ),
                "parsing_error": None,
            }

    class Model:
        def with_structured_output(self, _schema, *, include_raw=False, **_kwargs):
            assert include_raw is True
            return Runnable()

    report = evaluate_shadow_cases(
        load_cases(CASES)[:2],
        AdaptiveRouter(
            mode="shadow",
            decision_model=Model(),
            confidence_floor=0.6,
            timeout_seconds=1,
            usage=UsageManager(tmp_path / "usage.jsonl"),
            usage_provider="qwen",
        ),
    )

    assert report.status == "complete"
    assert report.metrics.decision_model_calls == 2
    assert report.metrics.estimated_decision_tokens == 6
    assert report.metrics.model_fallback_rate == 0
    assert report.metrics.route_agreement_rate == 0
    assert report.metrics.llm_route_match_rate == 0
    assert report.metrics.llm_acceptable_agent_match_rate == 0
    assert report.cases[0].rule_task_type == "conversation"
    assert report.cases[0].llm_task_type == "research"
    assert report.cases[0].route_agreement is False
    assert report.cases[0].actual_task_type == "conversation"


def test_duplicate_case_ids_are_rejected(tmp_path: Path) -> None:
    """Prevent edits from silently double-counting one evaluation."""
    source = json.loads(CASES.read_text(encoding="utf-8").splitlines()[0])
    duplicate = tmp_path / "duplicate.jsonl"
    line = json.dumps(source, ensure_ascii=False)
    duplicate.write_text(f"{line}\n{line}\n", encoding="utf-8")

    with pytest.raises(ValueError, match="Duplicate eval case id"):
        load_cases(duplicate)


def test_runner_writes_a_report(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Keep the CLI output reusable by later shadow comparisons."""
    output = tmp_path / "rule.json"

    assert main(["--mode", "rule", "--output", str(output)]) == 0
    captured = capsys.readouterr()
    report = json.loads(output.read_text(encoding="utf-8"))
    stdout = json.loads(captured.out)

    assert report["mode"] == "rule"
    assert report["metrics"]["total"] >= 30
    assert stdout["metrics"] == report["metrics"]

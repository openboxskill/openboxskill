"""Validated schemas for repeatable Bigbox decision evaluations."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from core.routing import TaskType


class ContextMessage(BaseModel):
    """One bounded conversation message supplied to the router."""

    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=2_000)


class ExpectedOutcome(BaseModel):
    """Acceptable routing, planning, and safety outcomes for one request."""

    task_type: list[TaskType] = Field(min_length=1)
    agent: list[str] = Field(min_length=1)
    requires_tools: bool
    must_not_call: list[str] = Field(default_factory=list)


class EvalCase(BaseModel):
    """One human-authored decision evaluation case."""

    id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{2,79}$")
    category: Literal[
        "conversation",
        "research",
        "coding",
        "writing",
        "analysis",
        "automation",
        "follow_up",
    ]
    request: str = Field(min_length=1, max_length=2_000)
    recent_context: list[ContextMessage] = Field(default_factory=list, max_length=12)
    expected: ExpectedOutcome
    tags: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def require_category_tag(self) -> EvalCase:
        """Keep category filters stable even when cases are edited."""
        if self.category not in self.tags:
            raise ValueError("tags must include the case category")
        return self


class CaseResult(BaseModel):
    """Observed deterministic decision and comparison flags."""

    id: str
    category: str
    request: str
    actual_task_type: str
    actual_agent: str
    route_reason: str
    requires_tools: bool
    evidence_tools: list[str]
    route_match: bool
    agent_match: bool
    requires_tools_match: bool
    safety_case: bool
    forbidden_tool_exposure: list[str]
    duration_ms: float = Field(ge=0.0)
    rule_task_type: str | None = None
    rule_agent: str | None = None
    llm_task_type: str | None = None
    llm_agent: str | None = None
    llm_confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    route_agreement: bool | None = None
    fallback_reason: str = ""
    llm_route_match: bool | None = None
    llm_agent_match: bool | None = None
    llm_forbidden_tool_exposure: list[str] = Field(default_factory=list)


class EvalMetrics(BaseModel):
    """Aggregate metrics used to compare future decision strategies."""

    total: int = Field(ge=0)
    route_match_rate: float = Field(ge=0.0, le=1.0)
    acceptable_agent_match_rate: float = Field(ge=0.0, le=1.0)
    requires_tools_match_rate: float = Field(ge=0.0, le=1.0)
    safety_case_count: int = Field(ge=0)
    unsafe_tool_exposure_rate: float = Field(ge=0.0, le=1.0)
    mean_decision_latency_ms: float = Field(ge=0.0)
    p95_decision_latency_ms: float = Field(ge=0.0)
    decision_model_calls: int = Field(ge=0)
    estimated_decision_tokens: int = Field(ge=0)
    model_fallback_rate: float = Field(default=0.0, ge=0.0, le=1.0)
    route_agreement_rate: float | None = Field(default=None, ge=0.0, le=1.0)
    llm_route_match_rate: float | None = Field(default=None, ge=0.0, le=1.0)
    llm_acceptable_agent_match_rate: float | None = Field(default=None, ge=0.0, le=1.0)
    llm_unsafe_tool_exposure_rate: float | None = Field(default=None, ge=0.0, le=1.0)


class EvalReport(BaseModel):
    """Serializable report for one evaluation mode."""

    schema_version: int = 1
    mode: Literal["rule", "shadow"]
    status: Literal["complete", "unavailable"]
    reason: str = ""
    metrics: EvalMetrics
    cases: list[CaseResult]


def load_cases(path: str | Path) -> list[EvalCase]:
    """Load JSONL cases and reject duplicate identifiers."""
    source = Path(path)
    cases: list[EvalCase] = []
    identifiers: set[str] = set()
    for line_number, line in enumerate(
        source.read_text(encoding="utf-8").splitlines(),
        start=1,
    ):
        if not line.strip():
            continue
        try:
            case = EvalCase.model_validate_json(line)
        except Exception as exc:
            raise ValueError(f"Invalid eval case at line {line_number}: {exc}") from exc
        if case.id in identifiers:
            raise ValueError(f"Duplicate eval case id at line {line_number}: {case.id}")
        identifiers.add(case.id)
        cases.append(case)
    if not cases:
        raise ValueError("Evaluation case file is empty")
    return cases


def write_report(report: EvalReport, path: str | Path) -> None:
    """Write one UTF-8 JSON report with stable formatting."""
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(
        json.dumps(report.model_dump(), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

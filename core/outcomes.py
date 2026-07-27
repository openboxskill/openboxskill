"""Explicit boundary between internal execution and the user-visible reply."""

from __future__ import annotations

from typing import Any, TypedDict


class ExecutionOutcome(TypedDict):
    """Verifier-facing execution data that is never streamed directly."""

    status: str
    evidence: list[dict[str, Any]]
    draft: str
    tool_trace: list[dict[str, Any]]


class FinalResponseState(TypedDict):
    """The single assistant message produced after verification."""

    message_id: str
    content: str


def execution_outcome_from_result(result: dict[str, Any]) -> ExecutionOutcome:
    """Normalize a specialist result into the bounded workflow contract."""
    tool_trace = [
        dict(item) for item in (result.get("tool_trace") or []) if isinstance(item, dict)
    ]
    explicit_evidence = result.get("evidence")
    evidence = (
        [dict(item) for item in explicit_evidence if isinstance(item, dict)]
        if isinstance(explicit_evidence, list)
        else [dict(item) for item in tool_trace if item.get("success")]
    )
    return {
        "status": str(result.get("status") or "unknown"),
        "evidence": evidence,
        "draft": str(result.get("result") or ""),
        "tool_trace": tool_trace,
    }


def verification_result(outcome: ExecutionOutcome) -> dict[str, Any]:
    """Adapt the explicit outcome to the verifier's stable input shape."""
    return {
        "status": outcome["status"],
        "result": outcome["draft"],
        "evidence": outcome["evidence"],
        "tool_trace": outcome["tool_trace"],
    }

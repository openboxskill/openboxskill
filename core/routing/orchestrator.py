"""Conservative sequential-subtask decomposition and bounded synthesis."""

from __future__ import annotations

import hashlib
import re
from typing import Any, NotRequired, TypedDict

from core.routing.policy import AgentRouter

MAX_SUBTASKS = 4
MAX_SUBTASK_RESULT_CHARACTERS = 4_000


class SubtaskState(TypedDict):
    id: str
    request: str
    task_type: str
    agent: str
    status: str
    result: dict[str, Any]
    verification: dict[str, Any]
    subagent_id: NotRequired[str]


def _stable_id(request: str, index: int) -> str:
    digest = hashlib.sha256(f"{index}\0{request}".encode()).hexdigest()[:12]
    return f"subtask-{index + 1}-{digest}"


def _clean_parts(request: str) -> list[str]:
    explicit = [
        re.sub(r"^\s*(?:[-*]|\d+[.)、])\s*", "", item).strip()
        for item in re.split(r"[\r\n；]+", request)
        if item.strip()
    ]
    if len(explicit) >= 2:
        return explicit[:MAX_SUBTASKS]
    for connector in ("同时", "并且"):
        if connector in request:
            left, right = (item.strip(" ，,。") for item in request.split(connector, 1))
            if left and right:
                return [left, right]
    return [request.strip()]


def decompose_independent_subtasks(request: str) -> list[SubtaskState]:
    """Split only explicit or cross-domain deliverables; preserve dependent chains."""
    parts = _clean_parts(request)
    if len(parts) < 2 or any(len(item) < 4 for item in parts):
        return []
    if any(
        item.startswith(("然后", "再", "接着", "验证", "运行测试"))
        or any(pronoun in item[:8] for pronoun in ("这个", "那个", "它"))
        for item in parts[1:]
    ):
        return []

    router = AgentRouter()
    decisions = [router.route(item) for item in parts]
    explicit_separator = bool(re.search(r"[\r\n；]", request))
    if not explicit_separator and len({item.task_type for item in decisions}) < 2:
        return []

    return [
        {
            "id": _stable_id(part, index),
            "request": part,
            "task_type": decision.task_type,
            "agent": decision.agent_name,
            "status": "pending",
            "result": {},
            "verification": {},
        }
        for index, (part, decision) in enumerate(zip(parts, decisions, strict=True))
    ]


def bounded_subtask_result(result: dict[str, Any]) -> dict[str, Any]:
    """Keep checkpoint evidence useful without copying unbounded model/tool output."""
    tools = [
        {
            "name": str(item.get("name", ""))[:100],
            "success": bool(item.get("success")),
            "approval": str(item.get("approval", ""))[:30],
            "summary": str(item.get("summary", ""))[:500],
        }
        for item in (result.get("tool_trace") or [])[:20]
    ]
    return {
        "status": str(result.get("status", "unknown"))[:30],
        "result": str(result.get("result", ""))[:MAX_SUBTASK_RESULT_CHARACTERS],
        "tool_evidence": tools,
    }


def synthesize_subtask_results(subtasks: list[SubtaskState]) -> dict[str, Any]:
    """Produce a transparent fallback synthesis that always discloses incompleteness."""
    sections = []
    incomplete = False
    evidence = []
    for index, subtask in enumerate(subtasks, start=1):
        verification = subtask.get("verification") or {}
        status = str(verification.get("status") or subtask.get("status") or "unknown")
        incomplete = incomplete or status != "complete"
        result = subtask.get("result") or {}
        sections.append(
            f"{index}. {subtask['request']} [{status}]\n"
            f"{str(result.get('result', ''))[:MAX_SUBTASK_RESULT_CHARACTERS]}"
        )
        evidence.append(
            {
                "subtask_id": subtask["id"],
                "status": status,
                "tool_evidence": result.get("tool_evidence", []),
            }
        )
    return {
        "status": "incomplete" if incomplete else "success",
        "result": "\n\n".join(sections),
        "subtasks": subtasks,
        "evidence": evidence,
    }

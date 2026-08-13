"""Value-free projection helpers for durable permission history."""

from __future__ import annotations

import re
from typing import Any

_OUTCOMES = {
    "blocked",
    "exception_approved",
    "exception_denied",
    "exception_timeout",
    "exception_cancelled",
}


def project_permission_event(payload: Any) -> dict[str, Any] | None:
    """Return only bounded non-value fields, dropping malformed events."""
    if not isinstance(payload, dict):
        return None
    event_id = str(payload.get("event_id") or "")
    run_sha256 = str(payload.get("run_sha256") or "")
    tool = str(payload.get("tool") or "")
    code = str(payload.get("code") or "")
    scope = str(payload.get("scope") or "")
    category = str(payload.get("category") or "")
    operation = str(payload.get("operation") or "")
    outcome = str(payload.get("outcome") or "")
    rule_sha256 = payload.get("rule_sha256")
    if not (
        re.fullmatch(r"permission_[0-9a-f]{32}", event_id)
        and re.fullmatch(r"[0-9a-f]{64}", run_sha256)
        and 1 <= len(tool) <= 200
        and 1 <= len(code) <= 100
        and scope in {"task", "global"}
        and 1 <= len(category) <= 50
        and 1 <= len(operation) <= 50
        and outcome in _OUTCOMES
        and (
            rule_sha256 is None
            or re.fullmatch(r"[0-9a-f]{64}", str(rule_sha256))
        )
    ):
        return None
    try:
        occurred_at = float(payload.get("occurred_at"))
    except (TypeError, ValueError):
        return None
    if occurred_at <= 0:
        return None
    return {
        "event_id": event_id,
        "run_sha256": run_sha256,
        "occurred_at": occurred_at,
        "tool": tool,
        "code": code,
        "scope": scope,
        "category": category,
        "operation": operation,
        "rule_sha256": str(rule_sha256) if rule_sha256 is not None else None,
        "outcome": outcome,
    }

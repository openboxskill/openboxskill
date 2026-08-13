"""Pure windowed aggregation over the append-only usage ledger."""

from __future__ import annotations

import json
import math
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

WINDOWS: dict[str, timedelta] = {
    "24h": timedelta(hours=24),
    "7d": timedelta(days=7),
    "30d": timedelta(days=30),
}

MODEL_CALL_KINDS = frozenset(
    {
        "model",
        "model_circuit_skip",
        "final_response",
        "tool_output_compressor",
        "session_summary",
        "verifier_decision",
        "goal_completion_audit",
        "router_decision",
        "planner_decision",
        "synthesizer",
    }
)

_RATE_OUTCOMES = {
    "verifier_decision": ("retry", "incomplete"),
    "goal_completion_audit": ("continue",),
}


def iter_events(path: str | Path) -> Iterator[dict[str, Any]]:
    """Yield valid ledger events; corrupt lines are skipped silently."""
    ledger = Path(path)
    if not ledger.exists():
        return
    for line in ledger.read_text(encoding="utf-8").splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict):
            yield event


def _parse_timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed


def _safe_int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _percentile(sorted_values: list[int], percent: int) -> int:
    """Nearest-rank percentile over pre-sorted non-empty values."""
    rank = max(1, math.ceil(percent / 100 * len(sorted_values)))
    return sorted_values[rank - 1]


def _group_stats(events: list[dict[str, Any]]) -> dict[str, Any]:
    durations = sorted(_safe_int(event.get("duration_ms")) for event in events)
    calls = len(events)
    failures = sum(1 for event in events if not event.get("success"))
    fallbacks = sum(1 for event in events if event.get("fallback") is True)
    return {
        "calls": calls,
        "successes": calls - failures,
        "failures": failures,
        "failure_rate": round(failures / calls, 4) if calls else 0.0,
        "fallbacks": fallbacks,
        "fallback_rate": round(fallbacks / calls, 4) if calls else 0.0,
        "duration_p50_ms": _percentile(durations, 50) if durations else 0,
        "duration_p95_ms": _percentile(durations, 95) if durations else 0,
        "input_tokens": sum(_safe_int(event.get("input_tokens")) for event in events),
        "output_tokens": sum(_safe_int(event.get("output_tokens")) for event in events),
        "cached_tokens": sum(_safe_int(event.get("cached_tokens")) for event in events),
    }


def _group_by(
    events: list[dict[str, Any]],
    field: str,
) -> dict[str, dict[str, Any]]:
    """Group events by an optional string field; empty groups are omitted."""
    groups: dict[str, list[dict[str, Any]]] = {}
    for event in events:
        value = event.get(field)
        if not value:
            continue
        groups.setdefault(str(value), []).append(event)
    return {
        name: _group_stats(items)
        for name, items in sorted(groups.items())
        if items
    }


def _outcome_stats(events: list[dict[str, Any]]) -> dict[str, Any]:
    """Outcome decision counts and rates for verifier/goal-audit kinds."""
    result: dict[str, Any] = {}
    for kind, rate_keys in _RATE_OUTCOMES.items():
        relevant = [event for event in events if event.get("kind") == kind]
        if not relevant:
            continue
        counts: dict[str, int] = {}
        for event in relevant:
            outcome = event.get("outcome")
            if outcome:
                counts[str(outcome)] = counts.get(str(outcome), 0) + 1
        entry: dict[str, Any] = {"total": len(relevant), "outcomes": counts}
        for key in rate_keys:
            entry[f"{key}_rate"] = round(counts.get(key, 0) / len(relevant), 4)
        result[kind] = entry
    return result


def aggregate_windows(
    path: str | Path,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Rebuild per-window stats from the current ledger file only."""
    reference = now or datetime.now(UTC)
    events: list[tuple[datetime, dict[str, Any]]] = []
    for event in iter_events(path):
        timestamp = _parse_timestamp(event.get("timestamp"))
        if timestamp is None:
            continue
        events.append((timestamp, event))

    windows: dict[str, Any] = {}
    for name, delta in WINDOWS.items():
        since = reference - delta
        selected = [event for ts, event in events if since < ts <= reference]
        model_calls = sum(
            1 for event in selected if event.get("kind") in MODEL_CALL_KINDS
        )
        windows[name] = {
            "window": name,
            "since": since.isoformat(),
            "model_calls": model_calls,
            "total": _group_stats(selected),
            "by_policy": _group_by(selected, "policy"),
            "by_task_type": _group_by(selected, "task_type"),
            "by_tier": _group_by(selected, "model_tier"),
            "by_context_bucket": _group_by(selected, "context_bucket"),
            "outcomes": _outcome_stats(selected),
        }
    return {
        "generated_at": reference.isoformat(),
        "source": "bigbox_local_ledger",
        "windows": windows,
    }

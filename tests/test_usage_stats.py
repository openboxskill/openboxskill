"""Windowed aggregation, rotation, and suggestion tests for the usage ledger."""

from __future__ import annotations

import json
import threading
from datetime import UTC, datetime, timedelta

from usage.aggregation import aggregate_windows
from usage.manager import UsageManager, context_bucket_for, selection_usage_kwargs
from usage.suggestions import ALLOWED_SUGGESTION_KINDS, build_suggestions

NOW = datetime(2026, 8, 12, 12, 0, 0, tzinfo=UTC)


def _write_events(path, events):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as handle:
        for event in events:
            handle.write(json.dumps(event, ensure_ascii=False) + "\n")


def _event(ts, **overrides):
    base = {
        "timestamp": ts.isoformat(),
        "provider": "qwen",
        "kind": "model",
        "success": True,
        "duration_ms": 10,
        "input_tokens": 1,
        "output_tokens": 1,
        "cached_tokens": 0,
    }
    base.update(overrides)
    return base


def test_window_boundary_excludes_exactly_24h_but_includes_7d(tmp_path):
    path = tmp_path / "usage.jsonl"
    _write_events(
        path,
        [
            _event(NOW - timedelta(hours=24)),  # exactly on the 24h boundary
            _event(NOW - timedelta(hours=23, minutes=59)),
            _event(NOW - timedelta(days=2)),
        ],
    )

    stats = aggregate_windows(path, now=NOW)

    assert stats["windows"]["24h"]["total"]["calls"] == 1
    assert stats["windows"]["7d"]["total"]["calls"] == 3
    assert stats["windows"]["30d"]["total"]["calls"] == 3


def test_percentiles_and_grouping_are_exact(tmp_path):
    path = tmp_path / "usage.jsonl"
    events = [
        _event(
            NOW - timedelta(hours=1),
            duration_ms=index,
            policy="balanced" if index % 2 else "quality",
            model_tier="fast" if index <= 10 else "primary",
            task_type="conversation",
            context_bucket="short",
            fallback=index == 3,
            success=index != 5,
        )
        for index in range(1, 21)
    ]
    _write_events(path, events)

    window = aggregate_windows(path, now=NOW)["windows"]["24h"]

    assert window["total"]["calls"] == 20
    assert window["total"]["duration_p50_ms"] == 10
    assert window["total"]["duration_p95_ms"] == 19
    assert window["total"]["failure_rate"] == round(1 / 20, 4)
    assert window["total"]["fallback_rate"] == round(1 / 20, 4)
    assert set(window["by_policy"]) == {"balanced", "quality"}
    assert window["by_tier"]["fast"]["calls"] == 10
    assert window["by_tier"]["primary"]["calls"] == 10
    assert window["by_task_type"]["conversation"]["calls"] == 20
    assert window["by_context_bucket"]["short"]["calls"] == 20
    assert window["model_calls"] == 20


def test_outcome_rates_for_verifier_and_goal_audit(tmp_path):
    path = tmp_path / "usage.jsonl"
    events = [
        _event(NOW - timedelta(hours=1), kind="verifier_decision", outcome="retry"),
        _event(NOW - timedelta(hours=1), kind="verifier_decision", outcome="complete"),
        _event(NOW - timedelta(hours=1), kind="verifier_decision", outcome="incomplete"),
        _event(NOW - timedelta(hours=1), kind="verifier_decision", outcome="complete"),
        _event(NOW - timedelta(hours=1), kind="goal_completion_audit", outcome="continue"),
        _event(NOW - timedelta(hours=1), kind="goal_completion_audit", outcome="complete"),
    ]
    _write_events(path, events)

    outcomes = aggregate_windows(path, now=NOW)["windows"]["7d"]["outcomes"]

    assert outcomes["verifier_decision"]["total"] == 4
    assert outcomes["verifier_decision"]["retry_rate"] == 0.25
    assert outcomes["verifier_decision"]["incomplete_rate"] == 0.25
    assert outcomes["goal_completion_audit"]["continue_rate"] == 0.5


def test_corrupt_and_legacy_lines_are_tolerated(tmp_path):
    path = tmp_path / "usage.jsonl"
    path.write_text(
        "not-json\n"
        + json.dumps(["a", "list"])
        + "\n"
        + json.dumps({"kind": "model"})  # missing provider
        + "\n"
        + json.dumps(_event(NOW - timedelta(hours=1)))  # legacy: no new fields
        + "\n"
        + json.dumps(_event(NOW - timedelta(hours=2), policy="balanced"))
        + "\n",
        encoding="utf-8",
    )

    window = aggregate_windows(path, now=NOW)["windows"]["24h"]

    assert window["total"]["calls"] == 2
    assert window["by_policy"] == {"balanced": window["by_policy"]["balanced"]}
    assert window["by_tier"] == {}
    assert window["outcomes"] == {}


def test_empty_ledger_aggregates_to_zero(tmp_path):
    stats = aggregate_windows(tmp_path / "usage.jsonl", now=NOW)

    assert stats["windows"]["24h"]["total"]["calls"] == 0
    assert stats["windows"]["7d"]["model_calls"] == 0


def test_rotation_preserves_totals_in_snapshot(tmp_path):
    path = tmp_path / "usage.jsonl"
    usage = UsageManager(path, max_bytes=1024)
    for _ in range(10):
        usage.record(
            "qwen",
            "model",
            success=True,
            duration_ms=5,
            input_tokens=3,
            output_tokens=2,
        )

    summary = usage.summary()

    assert summary["total_calls"] == 10
    assert summary["providers"]["qwen"]["input_tokens"] == 30
    assert usage.snapshot_path.exists()
    assert usage.backup_path.exists()
    current_calls = sum(
        1
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    )
    snapshot = json.loads(usage.snapshot_path.read_text(encoding="utf-8"))
    assert snapshot["providers"]["qwen"]["calls"] + current_calls == 10


def test_concurrent_appends_with_rotation_lose_nothing(tmp_path):
    path = tmp_path / "usage.jsonl"
    usage = UsageManager(path, max_bytes=2048)

    def writer(count):
        for _ in range(count):
            usage.record("qwen", "model", success=True, duration_ms=1)

    threads = [threading.Thread(target=writer, args=(25,)) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert usage.summary()["total_calls"] == 100


def test_record_new_fields_and_legacy_call_compatibility(tmp_path):
    path = tmp_path / "usage.jsonl"
    usage = UsageManager(path)
    usage.record(
        "qwen",
        "model",
        success=True,
        duration_ms=10,
        policy="balanced",
        task_type="conversation",
        context_ratio=0.8,
        fallback=True,
        outcome="complete",
    )
    usage.record("qwen", "model", success=True, duration_ms=10)

    lines = path.read_text(encoding="utf-8").splitlines()
    first = json.loads(lines[0])
    second = json.loads(lines[1])
    assert first["policy"] == "balanced"
    assert first["task_type"] == "conversation"
    assert first["context_bucket"] == "long"
    assert first["fallback"] is True
    assert first["outcome"] == "complete"
    assert "policy" not in second
    assert "context_bucket" not in second
    assert "fallback" not in second


def test_context_bucket_boundaries():
    assert context_bucket_for(None) is None
    assert context_bucket_for(0.1) == "short"
    assert context_bucket_for(0.5) == "medium"
    assert context_bucket_for(0.9) == "long"
    assert context_bucket_for(0.1, truncated=True) == "truncated"


def test_selection_usage_kwargs_maps_router_dict():
    kwargs = selection_usage_kwargs(
        {
            "policy": "balanced",
            "tier": "fast",
            "model": "qwen3.6-flash",
            "reason_code": "balanced_eligible",
            "context_ratio": 0.4,
            "task_type": "conversation",
            "run_id": "run-1",
        }
    )
    assert kwargs["model_tier"] == "fast"
    assert kwargs["policy"] == "balanced"
    assert kwargs["task_type"] == "conversation"
    assert kwargs["context_ratio"] == 0.4
    assert kwargs["context_truncated"] is False
    assert selection_usage_kwargs(None)["model"] is None


def _stats(window):
    return {"windows": {"7d": window}}


def test_suggestions_unavailable_below_sample_threshold():
    stats = _stats({"model_calls": 12, "total": {"calls": 12}})

    result = build_suggestions(
        stats, current_policy="balanced", current_long_context_ratio=0.65
    )

    assert result["status"] == "unavailable"
    assert "12" in result["reason"]
    assert result["suggestions"] == []
    assert result["sample_size"] == 12


def test_suggestions_flag_fast_tier_failures_with_protection_statement():
    stats = _stats(
        {
            "model_calls": 40,
            "total": {"calls": 40, "failure_rate": 0.1, "duration_p95_ms": 900},
            "by_tier": {
                "fast": {"calls": 15, "failure_rate": 0.2},
                "primary": {"calls": 25, "failure_rate": 0.04},
            },
            "outcomes": {},
            "by_context_bucket": {},
        }
    )

    result = build_suggestions(
        stats, current_policy="balanced", current_long_context_ratio=0.65
    )

    assert result["status"] == "ok"
    suggestion = next(item for item in result["suggestions"] if item["id"] == "fast_tier_failures")
    assert suggestion["kind"] == "routing_mode"
    assert suggestion["proposed"] == "quality"
    assert suggestion["sample_size"] == 40
    assert "强制 MAX 保护规则" in suggestion["protection"]
    assert suggestion["auto_apply"] is False


def test_suggestions_flag_high_verifier_retry_rate():
    stats = _stats(
        {
            "model_calls": 35,
            "total": {"calls": 35, "failure_rate": 0.02},
            "by_tier": {},
            "outcomes": {
                "verifier_decision": {
                    "total": 12,
                    "retry_rate": 0.5,
                    "incomplete_rate": 0.1,
                }
            },
            "by_context_bucket": {},
        }
    )

    result = build_suggestions(
        stats, current_policy="performance", current_long_context_ratio=0.65
    )

    ids = {item["id"] for item in result["suggestions"]}
    assert "verifier_retry_rate" in ids


def test_suggestions_never_touch_protected_rules():
    stats = _stats(
        {
            "model_calls": 60,
            "total": {"calls": 60, "failure_rate": 0.01, "duration_p95_ms": 800},
            "by_tier": {
                "fast": {"calls": 20, "failure_rate": 0.3},
                "primary": {"calls": 40, "failure_rate": 0.0},
            },
            "outcomes": {
                "verifier_decision": {"total": 15, "retry_rate": 0.4}
            },
            "by_context_bucket": {
                "long": {"calls": 20},
                "truncated": {"calls": 10},
                "short": {"calls": 5},
            },
        }
    )

    result = build_suggestions(
        stats, current_policy="quality", current_long_context_ratio=0.65
    )

    assert result["suggestions"]
    for suggestion in result["suggestions"]:
        assert suggestion["kind"] in ALLOWED_SUGGESTION_KINDS
        assert suggestion["auto_apply"] is False
        assert "保护规则" in suggestion["protection"]
        serialized = json.dumps(suggestion, ensure_ascii=False)
        assert "active_goal" not in serialized
        assert "quality_guard" not in serialized

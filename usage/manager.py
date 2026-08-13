"""Append-only local usage ledger with aggregate summaries."""

from __future__ import annotations

import json
import os
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock
from typing import Any

from core.safety.trust import redact_data

DEFAULT_MAX_BYTES = 8 * 1024 * 1024

_NUMERIC_TOTAL_KEYS = (
    "calls",
    "successes",
    "failures",
    "duration_ms",
    "input_tokens",
    "output_tokens",
    "cached_tokens",
)


def context_bucket_for(
    ratio: float | None,
    *,
    truncated: bool = False,
) -> str | None:
    """Discretize a context fill ratio into a privacy-safe bucket label."""
    if truncated:
        return "truncated"
    if ratio is None:
        return None
    try:
        value = float(ratio)
    except (TypeError, ValueError):
        return None
    if value < 0.33:
        return "short"
    if value < 0.66:
        return "medium"
    return "long"


def selection_usage_kwargs(model_selection: dict[str, Any] | None) -> dict[str, Any]:
    """Map one router model-selection dict onto UsageManager.record kwargs."""
    selection = model_selection or {}
    return {
        "model": selection.get("model"),
        "model_tier": selection.get("tier"),
        "route_reason": selection.get("reason_code"),
        "run_id": selection.get("run_id"),
        "policy": selection.get("policy"),
        "task_type": selection.get("task_type"),
        "context_ratio": selection.get("context_ratio"),
        "context_truncated": bool(selection.get("context_truncated")),
    }


def _empty_totals() -> dict[str, int]:
    return {
        "calls": 0,
        "successes": 0,
        "failures": 0,
        "duration_ms": 0,
        "input_tokens": 0,
        "output_tokens": 0,
        "cached_tokens": 0,
    }


class UsageManager:
    """Record invocation metadata without storing prompts, responses, or keys."""

    def __init__(self, path: str | Path, *, max_bytes: int = DEFAULT_MAX_BYTES) -> None:
        self.path = Path(path)
        self.max_bytes = max(1024, int(max_bytes))
        self._lock = Lock()

    @property
    def snapshot_path(self) -> Path:
        """Sidecar file holding numeric totals merged out before rotation."""
        return self.path.with_name(f"{self.path.stem}_totals.json")

    @property
    def backup_path(self) -> Path:
        """Single retained backup of the most recent rotated ledger."""
        return self.path.with_name(f"{self.path.name}.1")

    def record(
        self,
        provider: str,
        kind: str,
        *,
        success: bool,
        duration_ms: int,
        input_tokens: int = 0,
        output_tokens: int = 0,
        cached_tokens: int = 0,
        model: str | None = None,
        model_tier: str | None = None,
        route_reason: str | None = None,
        run_id: str | None = None,
        policy: str | None = None,
        task_type: str | None = None,
        context_ratio: float | None = None,
        context_truncated: bool = False,
        fallback: bool | None = None,
        outcome: str | None = None,
    ) -> None:
        """Append one privacy-safe usage event."""
        event = {
            "timestamp": datetime.now(UTC).isoformat(),
            "provider": provider,
            "kind": kind,
            "success": success,
            "duration_ms": max(0, duration_ms),
            "input_tokens": max(0, input_tokens),
            "output_tokens": max(0, output_tokens),
            "cached_tokens": max(0, cached_tokens),
        }
        for key, value in {
            "model": model,
            "model_tier": model_tier,
            "route_reason": route_reason,
            "run_id": run_id,
            "policy": policy,
            "task_type": task_type,
            "outcome": outcome,
        }.items():
            if value:
                event[key] = str(value)[:240]
        bucket = context_bucket_for(context_ratio, truncated=context_truncated)
        if bucket:
            event["context_bucket"] = bucket
        if fallback is not None:
            event["fallback"] = bool(fallback)
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(
                    json.dumps(redact_data(event), ensure_ascii=False) + "\n"
                )
            self._rotate_if_oversize_locked()

    def summary(self) -> dict[str, Any]:
        """Aggregate the current ledger plus the pre-rotation snapshot."""
        with self._lock:
            totals, kinds = self._snapshot_totals_locked()
            for event in self._iter_events(self.path):
                self._accumulate(totals, kinds, event)
        return {
            "providers": dict(sorted(totals.items())),
            "kinds": dict(sorted(kinds.items())),
            "total_calls": sum(item["calls"] for item in totals.values()),
            "source": "bigbox_local_ledger",
            "quota_note": "厂商余额仅在官方接口配置后提供",
        }

    @staticmethod
    def _accumulate(
        totals: defaultdict[str, dict[str, int]],
        kinds: defaultdict[str, dict[str, int]],
        event: dict[str, Any],
    ) -> None:
        provider_item = totals[str(event["provider"])]
        kind_item = kinds[str(event["kind"])]
        for item in (provider_item, kind_item):
            item["calls"] += 1
            item["successes" if event.get("success") else "failures"] += 1
            for key in _NUMERIC_TOTAL_KEYS:
                if key in {"calls", "successes", "failures"}:
                    continue
                try:
                    item[key] += int(event.get(key, 0))
                except (TypeError, ValueError):
                    continue

    @staticmethod
    def _iter_events(path: Path) -> list[dict[str, Any]]:
        """Parse valid ledger lines; corrupt or legacy lines are skipped."""
        if not path.exists():
            return []
        events = []
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                event = json.loads(line)
                event["provider"]
                event["kind"]
            except (KeyError, TypeError, ValueError, json.JSONDecodeError):
                continue
            if isinstance(event, dict):
                events.append(event)
        return events

    def _snapshot_totals_locked(
        self,
    ) -> tuple[defaultdict[str, dict[str, int]], defaultdict[str, dict[str, int]]]:
        """Load the pre-rotation numeric snapshot, tolerating corruption."""
        totals: defaultdict[str, dict[str, int]] = defaultdict(_empty_totals)
        kinds: defaultdict[str, dict[str, int]] = defaultdict(_empty_totals)
        if not self.snapshot_path.exists():
            return totals, kinds
        try:
            payload = json.loads(self.snapshot_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return totals, kinds
        for target, section in ((totals, "providers"), (kinds, "kinds")):
            entries = payload.get(section)
            if not isinstance(entries, dict):
                continue
            for name, values in entries.items():
                if not isinstance(values, dict):
                    continue
                item = target[str(name)]
                for key in _NUMERIC_TOTAL_KEYS:
                    try:
                        item[key] = max(0, int(values.get(key, 0)))
                    except (TypeError, ValueError):
                        continue
        return totals, kinds

    def _rotate_if_oversize_locked(self) -> None:
        """Fold current totals into the snapshot, then rotate the ledger."""
        try:
            if self.path.stat().st_size <= self.max_bytes:
                return
        except OSError:
            return
        try:
            totals, kinds = self._snapshot_totals_locked()
            for event in self._iter_events(self.path):
                self._accumulate(totals, kinds, event)
            snapshot = {
                "providers": dict(sorted(totals.items())),
                "kinds": dict(sorted(kinds.items())),
                "updated_at": datetime.now(UTC).isoformat(),
            }
            temporary = self.snapshot_path.with_name(f"{self.snapshot_path.name}.tmp")
            temporary.write_text(
                json.dumps(snapshot, ensure_ascii=False), encoding="utf-8"
            )
            os.replace(temporary, self.snapshot_path)
            os.replace(self.path, self.backup_path)
        except OSError:
            # Rotation must never drop the append path; retry on the next record.
            return


def extract_token_usage(value: Any) -> dict[str, int]:
    """Find common provider token fields in JSON-like tool output."""
    if isinstance(value, str):
        try:
            value = json.loads(value.removeprefix("exit_code=0\n"))
        except json.JSONDecodeError:
            return {"input_tokens": 0, "output_tokens": 0, "cached_tokens": 0}
    found = {"input_tokens": 0, "output_tokens": 0, "cached_tokens": 0}
    if isinstance(value, list):
        for item in value:
            nested = extract_token_usage(item)
            for key in found:
                found[key] += nested[key]
        return found
    if not isinstance(value, dict):
        return found
    if isinstance(value.get("totalUsage"), dict):
        return extract_token_usage(value["totalUsage"])
    aliases = {
        "input_tokens": ("input_tokens", "inputTokens", "input_other"),
        "output_tokens": ("output_tokens", "outputTokens", "output"),
        "cached_tokens": (
            "cached_input_tokens",
            "cache_read_tokens",
            "cacheReadTokens",
            "input_cache_read",
        ),
    }
    for target, names in aliases.items():
        for name in names:
            raw = value.get(name)
            if isinstance(raw, int):
                found[target] += raw
                break
    for key, nested_value in value.items():
        if key in {name for names in aliases.values() for name in names}:
            continue
        nested = extract_token_usage(nested_value)
        for target in found:
            found[target] += nested[target]
    return found

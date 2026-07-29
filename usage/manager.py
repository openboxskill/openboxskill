"""Append-only local usage ledger with aggregate summaries."""

from __future__ import annotations

import json
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock
from typing import Any

from core.safety.trust import redact_data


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

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._lock = Lock()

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
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(
                    json.dumps(redact_data(event), ensure_ascii=False) + "\n"
                )

    def summary(self) -> dict[str, Any]:
        """Aggregate all valid events by provider."""
        totals: defaultdict[str, dict[str, int]] = defaultdict(_empty_totals)
        kinds: defaultdict[str, dict[str, int]] = defaultdict(_empty_totals)
        if self.path.exists():
            for line in self.path.read_text(encoding="utf-8").splitlines():
                try:
                    event = json.loads(line)
                    provider_item = totals[str(event["provider"])]
                    kind_item = kinds[str(event["kind"])]
                    for item in (provider_item, kind_item):
                        item["calls"] += 1
                        item["successes" if event.get("success") else "failures"] += 1
                        for key in (
                            "duration_ms",
                            "input_tokens",
                            "output_tokens",
                            "cached_tokens",
                        ):
                            item[key] += int(event.get(key, 0))
                except (KeyError, TypeError, ValueError, json.JSONDecodeError):
                    continue
        return {
            "providers": dict(sorted(totals.items())),
            "kinds": dict(sorted(kinds.items())),
            "total_calls": sum(item["calls"] for item in totals.values()),
            "source": "bigbox_local_ledger",
            "quota_note": "厂商余额仅在官方接口配置后提供",
        }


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

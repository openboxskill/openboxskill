"""Provider resolution and explicit, privacy-safe model capability probes."""

from __future__ import annotations

import asyncio
import hashlib
import json
import sqlite3
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock
from time import monotonic
from typing import Any
from urllib.parse import urlsplit

from langchain_core.messages import HumanMessage
from pydantic import BaseModel

from config.settings import Settings
from usage.manager import UsageManager, extract_token_usage


@dataclass(frozen=True, slots=True)
class ModelResolution:
    """Secret-free explanation of the configured and effective model path."""

    configured_provider: str
    effective_provider: str
    effective_model: str
    decision_model: str
    configuration_state: str
    reason_code: str
    candidates: tuple[dict[str, str], ...]
    endpoint: str | None
    fingerprint: str

    def to_dict(self) -> dict[str, Any]:
        value = asdict(self)
        value["candidates"] = list(self.candidates)
        return value


def resolve_model_runtime(settings: Settings) -> ModelResolution:
    """Resolve provider choice once and retain every skipped candidate reason."""
    configured = settings.llm_provider
    candidates: list[dict[str, str]] = []

    def candidate(provider: str, configured_key: bool) -> bool:
        status = "selected" if configured_key else "skipped"
        reason = "credential_configured" if configured_key else "credential_missing"
        candidates.append({"provider": provider, "status": status, "reason_code": reason})
        return configured_key

    if configured == "local":
        effective, reason = "local", "local_selected"
    elif configured == "qwen":
        effective = "qwen" if candidate("qwen", bool(settings.qwen_api_key)) else "local"
        reason = "qwen_selected" if effective == "qwen" else "qwen_credential_missing"
    elif configured == "openai":
        effective = "openai" if candidate("openai", bool(settings.openai_api_key)) else "local"
        reason = "openai_selected" if effective == "openai" else "openai_credential_missing"
    else:
        qwen_ready = candidate("qwen", bool(settings.qwen_api_key))
        if qwen_ready:
            effective, reason = "qwen", "auto_selected_qwen"
            candidates.append(
                {
                    "provider": "openai",
                    "status": "standby" if settings.openai_api_key else "skipped",
                    "reason_code": (
                        "credential_configured"
                        if settings.openai_api_key
                        else "credential_missing"
                    ),
                }
            )
        elif candidate("openai", bool(settings.openai_api_key)):
            effective, reason = "openai", "auto_selected_openai"
        else:
            effective, reason = "local", "auto_no_cloud_credentials"

    if effective == "qwen":
        model = settings.qwen_model
        decision_model = settings.qwen_decision_model
        endpoint = _safe_endpoint(settings.qwen_base_url)
        state = "ready_to_probe"
    elif effective == "openai":
        model = decision_model = settings.openai_model
        endpoint = "https://api.openai.com"
        state = "ready_to_probe"
    else:
        model = decision_model = "local-planner"
        endpoint = None
        state = "local" if configured == "local" else "fallback"

    fingerprint_input = json.dumps(
        {
            "configured_provider": configured,
            "effective_provider": effective,
            "model": model,
            "decision_model": decision_model,
            "endpoint_hash": (
                hashlib.sha256(settings.qwen_base_url.encode()).hexdigest()
                if effective == "qwen"
                else None
            ),
            "temperature": (
                settings.qwen_temperature
                if effective == "qwen"
                else settings.openai_temperature
                if effective == "openai"
                else None
            ),
            "reasoning_effort": (
                settings.qwen_reasoning_effort if effective == "qwen" else None
            ),
            "credential_configured": effective != "local",
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return ModelResolution(
        configured_provider=configured,
        effective_provider=effective,
        effective_model=model,
        decision_model=decision_model,
        configuration_state=state,
        reason_code=reason,
        candidates=tuple(candidates),
        endpoint=endpoint,
        fingerprint=hashlib.sha256(fingerprint_input.encode()).hexdigest()[:24],
    )


def cloud_provider_chain(settings: Settings) -> tuple[str, ...]:
    """Return configured cloud candidates without treating local mode as a model."""
    if settings.llm_provider == "qwen":
        return ("qwen",) if settings.qwen_api_key else ()
    if settings.llm_provider == "openai":
        return ("openai",) if settings.openai_api_key else ()
    if settings.llm_provider == "local":
        return ()
    return tuple(
        provider
        for provider, configured in (
            ("qwen", settings.qwen_api_key),
            ("openai", settings.openai_api_key),
        )
        if configured
    )


def _safe_endpoint(value: str) -> str:
    parsed = urlsplit(value)
    return f"{parsed.scheme}://{parsed.netloc}" if parsed.scheme and parsed.netloc else "invalid"


class ModelProbeStore:
    """Bounded SQLite evidence store containing no prompts, responses, or credentials."""

    def __init__(self, path: str | Path, *, keep: int = 50) -> None:
        self.path = Path(path)
        self.keep = max(1, keep)
        self._lock = Lock()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS model_probes (
                    probe_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    fingerprint TEXT NOT NULL,
                    checked_at TEXT NOT NULL,
                    provider TEXT NOT NULL,
                    model TEXT NOT NULL,
                    target TEXT NOT NULL DEFAULT 'primary',
                    status TEXT NOT NULL,
                    reason_code TEXT NOT NULL,
                    error_type TEXT,
                    duration_ms INTEGER NOT NULL,
                    generation INTEGER NOT NULL
                )
                """
            )
            columns = {
                row[1]
                for row in connection.execute("PRAGMA table_info(model_probes)").fetchall()
            }
            if "target" not in columns:
                connection.execute(
                    "ALTER TABLE model_probes "
                    "ADD COLUMN target TEXT NOT NULL DEFAULT 'primary'"
                )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_model_probes_fingerprint "
                "ON model_probes(fingerprint, probe_id DESC)"
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_model_probes_target "
                "ON model_probes(fingerprint, target, probe_id DESC)"
            )

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path, timeout=5)

    def latest(self, fingerprint: str, target: str = "primary") -> dict[str, Any] | None:
        with self._lock, self._connect() as connection:
            row = connection.execute(
                """SELECT checked_at, provider, model, status, reason_code, error_type,
                          duration_ms, generation
                   FROM model_probes WHERE fingerprint = ? AND target = ?
                   ORDER BY probe_id DESC LIMIT 1""",
                (fingerprint, target),
            ).fetchone()
        if row is None:
            return None
        keys = (
            "checked_at", "provider", "model", "status", "reason_code", "error_type",
            "duration_ms", "generation",
        )
        return dict(zip(keys, row, strict=True))

    def record(self, fingerprint: str, result: dict[str, Any]) -> None:
        values = (
            fingerprint,
            result["checked_at"],
            result["provider"],
            result["model"],
            result.get("target", "primary"),
            result["status"],
            result["reason_code"],
            result.get("error_type"),
            result["duration_ms"],
            result["generation"],
        )
        with self._lock, self._connect() as connection:
            connection.execute(
                """INSERT INTO model_probes (
                       fingerprint, checked_at, provider, model, target, status,
                       reason_code, error_type, duration_ms, generation
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                values,
            )
            connection.execute(
                "DELETE FROM model_probes WHERE probe_id NOT IN "
                "(SELECT probe_id FROM model_probes ORDER BY probe_id DESC LIMIT ?)",
                (self.keep,),
            )

    def clear(self) -> None:
        with self._lock, self._connect() as connection:
            connection.execute("DELETE FROM model_probes")


class ModelCapabilityMonitor:
    """Build local snapshots and run one explicit, bounded live model probe."""

    def __init__(
        self,
        path: str | Path,
        *,
        model_factory: Callable[[Settings], Any] | None = None,
        decision_model_factory: Callable[[Settings], Any] | None = None,
    ) -> None:
        self.store = ModelProbeStore(path)
        self._model_factory = model_factory
        self._decision_model_factory = decision_model_factory
        self._probe_lock = asyncio.Lock()

    def snapshot(self, settings: Settings) -> dict[str, Any]:
        resolution = resolve_model_runtime(settings)
        probes = {
            target: self.store.latest(resolution.fingerprint, target)
            for target in ("primary", "decision")
        }
        if resolution.effective_provider == "local":
            availability = "local"
        elif any(result is None for result in probes.values()):
            availability = "unverified"
        elif all(result["status"] == "available" for result in probes.values()):
            availability = "verified"
        elif probes["primary"]["status"] == "available":
            availability = "degraded"
        else:
            availability = "unavailable"
        return {
            **resolution.to_dict(),
            "availability": availability,
            "last_probe": probes["primary"],
            "probes": probes,
        }

    async def probe(
        self,
        settings: Settings,
        *,
        generation: int,
        usage: UsageManager | None = None,
    ) -> dict[str, Any]:
        async with self._probe_lock:
            resolution = resolve_model_runtime(settings)
            if resolution.effective_provider == "local":
                result = self._local_result(resolution, generation)
                results = {
                    target: {**result, "target": target}
                    for target in ("primary", "decision")
                }
                for target_result in results.values():
                    self.store.record(resolution.fingerprint, target_result)
                return {**result, "availability": "local", "results": results}

            primary = await self._probe_target(
                settings,
                resolution,
                target="primary",
                generation=generation,
                usage=usage,
            )
            decision = await self._probe_target(
                settings,
                resolution,
                target="decision",
                generation=generation,
                usage=usage,
            )
            both_available = primary["status"] == decision["status"] == "available"
            failure_reason = (
                primary["reason_code"]
                if primary["status"] != "available"
                else decision["reason_code"]
            )
            return {
                "checked_at": decision["checked_at"],
                "provider": resolution.effective_provider,
                "model": resolution.effective_model,
                "decision_model": resolution.decision_model,
                "status": "available" if both_available else "unavailable",
                "reason_code": (
                    "all_model_paths_available"
                    if both_available
                    else failure_reason
                ),
                "error_type": (
                    None
                    if both_available
                    else (
                        primary["error_type"]
                        if primary["status"] != "available"
                        else decision["error_type"]
                    )
                ),
                "generation": generation,
                "duration_ms": primary["duration_ms"] + decision["duration_ms"],
                "availability": self.snapshot(settings)["availability"],
                "results": {"primary": primary, "decision": decision},
            }

    @staticmethod
    def _local_result(
        resolution: ModelResolution,
        generation: int,
    ) -> dict[str, Any]:
        return {
            "checked_at": datetime.now(UTC).isoformat(),
            "provider": resolution.effective_provider,
            "model": resolution.effective_model,
            "status": "available",
            "reason_code": "local_runtime_available",
            "error_type": None,
            "duration_ms": 0,
            "generation": generation,
        }

    async def _probe_target(
        self,
        settings: Settings,
        resolution: ModelResolution,
        *,
        target: str,
        generation: int,
        usage: UsageManager | None,
    ) -> dict[str, Any]:
        started = monotonic()
        result: dict[str, Any] = {
            "checked_at": datetime.now(UTC).isoformat(),
            "provider": resolution.effective_provider,
            "model": (
                resolution.effective_model if target == "primary" else resolution.decision_model
            ),
            "target": target,
            "status": "available",
            "reason_code": "live_probe_succeeded",
            "error_type": None,
            "duration_ms": 0,
            "generation": generation,
        }
        tokens = {"input_tokens": 0, "output_tokens": 0, "cached_tokens": 0}
        try:
            if target == "primary":
                factory = self._model_factory
                if factory is None:
                    from core.agent import create_chat_model

                    factory = create_chat_model
                model = factory(settings)
                if model is None:
                    raise RuntimeError("model client unavailable")
                response = await self._bounded_invoke(
                    model.ainvoke([HumanMessage(content="Reply only: OK")]),
                    settings,
                )
            else:
                factory = self._decision_model_factory
                if factory is None:
                    from core.structured import create_decision_model

                    factory = create_decision_model
                model = factory(settings)
                if model is None:
                    raise RuntimeError("decision model client unavailable")
                options = (
                    {"method": "function_calling"}
                    if resolution.effective_provider == "qwen"
                    else {}
                )
                runnable = model.with_structured_output(
                    _DecisionProbe,
                    include_raw=True,
                    **options,
                )
                structured_response = await self._bounded_invoke(
                    runnable.ainvoke([HumanMessage(content="Return ok=true")]),
                    settings,
                )
                if (
                    not isinstance(structured_response, dict)
                    or structured_response.get("parsing_error") is not None
                ):
                    raise _StructuredProbeError
                parsed = structured_response.get("parsed")
                validated = (
                    parsed
                    if isinstance(parsed, _DecisionProbe)
                    else _DecisionProbe.model_validate(parsed)
                )
                if not validated.ok:
                    raise _StructuredProbeError
                response = structured_response.get("raw")
            tokens = extract_token_usage(
                getattr(response, "usage_metadata", None)
                or getattr(response, "response_metadata", None)
            )
        except Exception as exc:  # noqa: BLE001 - classified provider evidence only
            result.update(
                status="unavailable",
                reason_code=_classify_probe_error(exc),
                error_type=type(exc).__name__,
            )
        result["duration_ms"] = int((monotonic() - started) * 1000)
        self.store.record(resolution.fingerprint, result)
        if usage is not None:
            usage.record(
                resolution.effective_provider,
                f"model_probe_{target}",
                success=result["status"] == "available",
                duration_ms=result["duration_ms"],
                **tokens,
            )
        return result

    @staticmethod
    async def _bounded_invoke(call: Any, settings: Settings) -> Any:
        timeout = min(30.0, max(1.0, settings.decision_timeout_seconds))
        async with asyncio.timeout(timeout):
            return await call


class _DecisionProbe(BaseModel):
    ok: bool


class _StructuredProbeError(RuntimeError):
    pass


def _classify_probe_error(exc: Exception) -> str:
    if isinstance(exc, _StructuredProbeError):
        return "structured_output_unavailable"
    if isinstance(exc, TimeoutError):
        return "probe_timeout"
    name = type(exc).__name__.casefold()
    if "authentication" in name or "permission" in name:
        return "authentication_failed"
    if "notfound" in name:
        return "model_not_found"
    if "ratelimit" in name:
        return "rate_limited"
    if any(part in name for part in ("connect", "network", "timeout")):
        return "network_error"
    if isinstance(exc, (ValueError, TypeError)):
        return "client_configuration_invalid"
    return "provider_error"

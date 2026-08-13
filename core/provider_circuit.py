"""Persistent cross-task circuit breaking for cloud model providers."""

from __future__ import annotations

import asyncio
import hashlib
import json
import sqlite3
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Lock
from typing import Any

from config.settings import Settings


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _as_utc(value: datetime | None) -> datetime:
    current = value or _utcnow()
    return current if current.tzinfo is not None else current.replace(tzinfo=UTC)


def _parse_time(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


class ProviderCircuitOpen(RuntimeError):
    """Raised before a request when a provider is known to be unhealthy."""

    def __init__(self, provider: str, retry_at: str | None, reason_code: str) -> None:
        super().__init__(f"Provider circuit is open: {provider}")
        self.provider = provider
        self.retry_at = retry_at
        self.reason_code = reason_code


def classify_provider_error(exc: Exception) -> tuple[str, int, int]:
    """Return reason, failures-to-open, and cooldown seconds without error text."""
    name = type(exc).__name__.casefold()
    status = getattr(exc, "status_code", None)
    response = getattr(exc, "response", None)
    status = status or getattr(response, "status_code", None)
    if status in {401, 403} or any(part in name for part in ("authentication", "permission")):
        return "authentication_failed", 1, 300
    if status == 404 or "notfound" in name:
        return "model_not_found", 1, 300
    if status == 429 or "ratelimit" in name:
        return "rate_limited", 2, 60
    if status is not None and 400 <= int(status) < 500:
        return "request_configuration_invalid", 1, 300
    if isinstance(exc, TimeoutError) or any(
        part in name for part in ("connect", "network", "timeout")
    ):
        return "network_error", 3, 30
    return "provider_error", 3, 30


def provider_circuit_key(settings: Settings, provider: str) -> str:
    """Build a secret-free identity that changes with operational model settings."""
    if provider == "qwen":
        values = {
            "provider": provider,
            "base_url": settings.qwen_base_url,
            "model": settings.qwen_model,
            "decision_model": settings.qwen_decision_model,
            "credential_hash": hashlib.sha256(
                (settings.qwen_api_key or "").encode()
            ).hexdigest(),
        }
    elif provider == "openai":
        values = {
            "provider": provider,
            "model": settings.openai_model,
            "credential_hash": hashlib.sha256(
                (settings.openai_api_key or "").encode()
            ).hexdigest(),
        }
    else:
        values = {"provider": provider}
    encoded = json.dumps(values, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()[:24]


class ProviderCircuitBreaker:
    """SQLite-backed circuit state shared by every task in this installation."""

    def __init__(
        self,
        path: str | Path,
        *,
        half_open_lease_seconds: int = 30,
        event_keep: int = 200,
    ) -> None:
        self.path = Path(path)
        self.half_open_lease_seconds = max(1, half_open_lease_seconds)
        self.event_keep = max(10, event_keep)
        self._lock = Lock()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS provider_circuits (
                    circuit_key TEXT PRIMARY KEY,
                    provider TEXT NOT NULL,
                    state TEXT NOT NULL DEFAULT 'closed',
                    consecutive_failures INTEGER NOT NULL DEFAULT 0,
                    retry_at TEXT,
                    probe_lease_until TEXT,
                    last_reason_code TEXT,
                    last_error_type TEXT,
                    last_failure_at TEXT,
                    last_success_at TEXT,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS provider_circuit_events (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    circuit_key TEXT NOT NULL,
                    provider TEXT NOT NULL,
                    event TEXT NOT NULL,
                    reason_code TEXT,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS ix_provider_circuit_events_recent
                ON provider_circuit_events(event_id DESC);
                """
            )

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=5)
        connection.row_factory = sqlite3.Row
        return connection

    def acquire(
        self,
        circuit_key: str,
        provider: str,
        *,
        now: datetime | None = None,
    ) -> str:
        """Acquire permission for a normal or exclusive half-open model call."""
        current = _as_utc(now)
        current_text = current.isoformat()
        with self._lock, self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT * FROM provider_circuits WHERE circuit_key = ?",
                (circuit_key,),
            ).fetchone()
            if row is None:
                connection.execute(
                    "INSERT INTO provider_circuits "
                    "(circuit_key, provider, updated_at) VALUES (?, ?, ?)",
                    (circuit_key, provider, current_text),
                )
                return "closed"
            if row["state"] == "closed":
                return "closed"
            retry_at = _parse_time(row["retry_at"])
            lease_until = _parse_time(row["probe_lease_until"])
            if row["state"] == "open" and retry_at is not None and current < retry_at:
                raise ProviderCircuitOpen(provider, row["retry_at"], row["last_reason_code"] or "")
            if row["state"] == "half_open" and lease_until is not None and current < lease_until:
                raise ProviderCircuitOpen(provider, row["retry_at"], "half_open_probe_in_progress")
            new_lease = (current + timedelta(seconds=self.half_open_lease_seconds)).isoformat()
            connection.execute(
                "UPDATE provider_circuits SET state = 'half_open', "
                "probe_lease_until = ?, updated_at = ? WHERE circuit_key = ?",
                (new_lease, current_text, circuit_key),
            )
            self._event(connection, circuit_key, provider, "half_open", row["last_reason_code"], current_text)
            return "half_open"

    def record_success(
        self,
        circuit_key: str,
        provider: str,
        *,
        now: datetime | None = None,
    ) -> None:
        current = _as_utc(now).isoformat()
        with self._lock, self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            previous = connection.execute(
                "SELECT state, consecutive_failures FROM provider_circuits WHERE circuit_key = ?",
                (circuit_key,),
            ).fetchone()
            connection.execute(
                "INSERT INTO provider_circuits "
                "(circuit_key, provider, state, consecutive_failures, last_success_at, updated_at) "
                "VALUES (?, ?, 'closed', 0, ?, ?) "
                "ON CONFLICT(circuit_key) DO UPDATE SET state = 'closed', "
                "consecutive_failures = 0, retry_at = NULL, probe_lease_until = NULL, "
                "last_reason_code = NULL, last_error_type = NULL, last_success_at = excluded.last_success_at, "
                "updated_at = excluded.updated_at",
                (circuit_key, provider, current, current),
            )
            if previous and (previous["state"] != "closed" or previous["consecutive_failures"]):
                self._event(connection, circuit_key, provider, "closed", "probe_succeeded", current)

    def record_failure(
        self,
        circuit_key: str,
        provider: str,
        exc: Exception,
        *,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        current = _as_utc(now)
        current_text = current.isoformat()
        reason, threshold, cooldown = classify_provider_error(exc)
        with self._lock, self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT state, consecutive_failures FROM provider_circuits WHERE circuit_key = ?",
                (circuit_key,),
            ).fetchone()
            failures = (int(row["consecutive_failures"]) if row else 0) + 1
            should_open = (row is not None and row["state"] == "half_open") or failures >= threshold
            state = "open" if should_open else "closed"
            retry_at = (
                (current + timedelta(seconds=cooldown)).isoformat() if should_open else None
            )
            connection.execute(
                "INSERT INTO provider_circuits (circuit_key, provider, state, consecutive_failures, "
                "retry_at, last_reason_code, last_error_type, last_failure_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(circuit_key) DO UPDATE SET state = excluded.state, "
                "consecutive_failures = excluded.consecutive_failures, retry_at = excluded.retry_at, "
                "probe_lease_until = NULL, last_reason_code = excluded.last_reason_code, "
                "last_error_type = excluded.last_error_type, last_failure_at = excluded.last_failure_at, "
                "updated_at = excluded.updated_at",
                (
                    circuit_key, provider, state, failures, retry_at, reason,
                    type(exc).__name__, current_text, current_text,
                ),
            )
            self._event(connection, circuit_key, provider, state if should_open else "failure", reason, current_text)
        return {"state": state, "reason_code": reason, "retry_at": retry_at}

    def snapshot(
        self,
        *,
        now: datetime | None = None,
        circuit_keys: set[str] | None = None,
    ) -> list[dict[str, Any]]:
        current = _as_utc(now)
        with self._lock, self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM provider_circuits ORDER BY provider, circuit_key"
            ).fetchall()
        result = []
        for row in rows:
            if circuit_keys is not None and row["circuit_key"] not in circuit_keys:
                continue
            retry_at = _parse_time(row["retry_at"])
            result.append(
                {
                    "provider": row["provider"],
                    "fingerprint": row["circuit_key"],
                    "state": row["state"],
                    "consecutive_failures": row["consecutive_failures"],
                    "retry_at": row["retry_at"],
                    "retry_in_seconds": max(0, int((retry_at - current).total_seconds())) if retry_at else 0,
                    "last_reason_code": row["last_reason_code"],
                    "last_error_type": row["last_error_type"],
                    "last_failure_at": row["last_failure_at"],
                    "last_success_at": row["last_success_at"],
                }
            )
        return result

    def reset(self, provider: str | None = None) -> int:
        with self._lock, self._connect() as connection:
            cursor = connection.execute(
                "DELETE FROM provider_circuits" if provider is None else
                "DELETE FROM provider_circuits WHERE provider = ?",
                () if provider is None else (provider,),
            )
        return cursor.rowcount

    def _event(
        self,
        connection: sqlite3.Connection,
        circuit_key: str,
        provider: str,
        event: str,
        reason: str | None,
        created_at: str,
    ) -> None:
        connection.execute(
            "INSERT INTO provider_circuit_events "
            "(circuit_key, provider, event, reason_code, created_at) VALUES (?, ?, ?, ?, ?)",
            (circuit_key, provider, event, reason, created_at),
        )
        connection.execute(
            "DELETE FROM provider_circuit_events WHERE event_id NOT IN "
            "(SELECT event_id FROM provider_circuit_events ORDER BY event_id DESC LIMIT ?)",
            (self.event_keep,),
        )


class CircuitProtectedModel:
    """Duck-typed LangChain runnable that applies one shared provider circuit."""

    def __init__(self, runnable: Any, breaker: ProviderCircuitBreaker, key: str, provider: str) -> None:
        self._runnable = runnable
        self._breaker = breaker
        self._key = key
        self._provider = provider

    def __getattr__(self, name: str) -> Any:
        return getattr(self._runnable, name)

    def _derived(self, runnable: Any) -> CircuitProtectedModel:
        return CircuitProtectedModel(runnable, self._breaker, self._key, self._provider)

    def bind_tools(self, *args: Any, **kwargs: Any) -> CircuitProtectedModel:
        return self._derived(self._runnable.bind_tools(*args, **kwargs))

    def with_structured_output(self, *args: Any, **kwargs: Any) -> CircuitProtectedModel:
        return self._derived(self._runnable.with_structured_output(*args, **kwargs))

    async def ainvoke(self, *args: Any, **kwargs: Any) -> Any:
        self._breaker.acquire(self._key, self._provider)
        try:
            if hasattr(self._runnable, "ainvoke"):
                result = await self._runnable.ainvoke(*args, **kwargs)
            else:
                result = await asyncio.to_thread(self._runnable.invoke, *args, **kwargs)
        except Exception as exc:
            self._breaker.record_failure(self._key, self._provider, exc)
            raise
        self._breaker.record_success(self._key, self._provider)
        return result

    def invoke(self, *args: Any, **kwargs: Any) -> Any:
        self._breaker.acquire(self._key, self._provider)
        try:
            result = self._runnable.invoke(*args, **kwargs)
        except Exception as exc:
            self._breaker.record_failure(self._key, self._provider, exc)
            raise
        self._breaker.record_success(self._key, self._provider)
        return result

    async def astream(self, *args: Any, **kwargs: Any) -> AsyncIterator[Any]:
        self._breaker.acquire(self._key, self._provider)
        try:
            async for item in self._runnable.astream(*args, **kwargs):
                yield item
        except Exception as exc:
            self._breaker.record_failure(self._key, self._provider, exc)
            raise
        self._breaker.record_success(self._key, self._provider)

    def stream(self, *args: Any, **kwargs: Any) -> Iterator[Any]:
        self._breaker.acquire(self._key, self._provider)
        try:
            yield from self._runnable.stream(*args, **kwargs)
        except Exception as exc:
            self._breaker.record_failure(self._key, self._provider, exc)
            raise
        self._breaker.record_success(self._key, self._provider)


def protect_model(
    model: Any | None,
    provider: str,
    settings: Settings,
    breaker: ProviderCircuitBreaker,
) -> Any | None:
    if model is None or provider == "local" or isinstance(model, CircuitProtectedModel):
        return model
    return CircuitProtectedModel(model, breaker, provider_circuit_key(settings, provider), provider)

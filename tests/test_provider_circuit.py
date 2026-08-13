"""Cross-task provider failure isolation and durable recovery."""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest

from config.settings import Settings
from core.provider_circuit import (
    CircuitProtectedModel,
    ProviderCircuitBreaker,
    ProviderCircuitOpen,
    provider_circuit_key,
)


class NetworkError(RuntimeError):
    pass


class AuthenticationError(RuntimeError):
    pass


class Model:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = 0

    async def ainvoke(self, _messages):
        self.calls += 1
        value = self.responses.pop(0)
        if isinstance(value, Exception):
            raise value
        return value


def test_network_failures_open_after_threshold_and_survive_restart(tmp_path):
    path = tmp_path / "circuits.sqlite"
    breaker = ProviderCircuitBreaker(path)
    now = datetime(2026, 8, 12, tzinfo=UTC)
    for offset in range(3):
        breaker.acquire("qwen-key", "qwen", now=now + timedelta(seconds=offset))
        result = breaker.record_failure(
            "qwen-key", "qwen", NetworkError("secret must not persist"),
            now=now + timedelta(seconds=offset),
        )
    assert result["state"] == "open"
    reopened = ProviderCircuitBreaker(path)
    with pytest.raises(ProviderCircuitOpen) as blocked:
        reopened.acquire("qwen-key", "qwen", now=now + timedelta(seconds=5))
    assert blocked.value.reason_code == "network_error"
    snapshot = reopened.snapshot(now=now + timedelta(seconds=5))[0]
    assert snapshot["consecutive_failures"] == 3
    assert "secret" not in str(snapshot)


def test_authentication_failure_opens_immediately(tmp_path):
    breaker = ProviderCircuitBreaker(tmp_path / "circuits.sqlite")
    now = datetime(2026, 8, 12, tzinfo=UTC)
    breaker.acquire("qwen-key", "qwen", now=now)
    result = breaker.record_failure(
        "qwen-key", "qwen", AuthenticationError("bad key"), now=now
    )
    assert result["state"] == "open"
    assert result["reason_code"] == "authentication_failed"


def test_half_open_grants_one_probe_and_success_closes(tmp_path):
    breaker = ProviderCircuitBreaker(tmp_path / "circuits.sqlite", half_open_lease_seconds=10)
    now = datetime(2026, 8, 12, tzinfo=UTC)
    breaker.acquire("qwen-key", "qwen", now=now)
    breaker.record_failure("qwen-key", "qwen", AuthenticationError(), now=now)
    probe_time = now + timedelta(minutes=6)
    assert breaker.acquire("qwen-key", "qwen", now=probe_time) == "half_open"
    with pytest.raises(ProviderCircuitOpen) as blocked:
        breaker.acquire("qwen-key", "qwen", now=probe_time)
    assert blocked.value.reason_code == "half_open_probe_in_progress"
    breaker.record_success("qwen-key", "qwen", now=probe_time)
    assert breaker.acquire("qwen-key", "qwen", now=probe_time) == "closed"
    assert breaker.snapshot(now=probe_time)[0]["consecutive_failures"] == 0


def test_concurrent_half_open_allows_exactly_one_probe(tmp_path):
    breaker = ProviderCircuitBreaker(tmp_path / "circuits.sqlite", half_open_lease_seconds=10)
    now = datetime(2026, 8, 12, tzinfo=UTC)
    breaker.acquire("qwen-key", "qwen", now=now)
    breaker.record_failure("qwen-key", "qwen", AuthenticationError(), now=now)
    probe_time = now + timedelta(minutes=6)

    def attempt() -> str:
        try:
            return breaker.acquire("qwen-key", "qwen", now=probe_time)
        except ProviderCircuitOpen:
            return "blocked"

    with ThreadPoolExecutor(max_workers=8) as executor:
        results = list(executor.map(lambda _: attempt(), range(8)))

    assert results.count("half_open") == 1
    assert results.count("blocked") == 7


def test_protected_models_share_state_across_tasks(tmp_path):
    breaker = ProviderCircuitBreaker(tmp_path / "circuits.sqlite")
    failing = Model([AuthenticationError("bad key")])
    untouched = Model(["must not call"])
    first = CircuitProtectedModel(failing, breaker, "shared", "qwen")
    second = CircuitProtectedModel(untouched, breaker, "shared", "qwen")

    with pytest.raises(AuthenticationError):
        asyncio.run(first.ainvoke([]))
    with pytest.raises(ProviderCircuitOpen):
        asyncio.run(second.ainvoke([]))
    assert failing.calls == 1
    assert untouched.calls == 0


def test_configuration_fingerprint_changes_without_exposing_credentials(tmp_path):
    first = Settings(
        _env_file=None,
        llm_provider="qwen",
        qwen_api_key="first-secret",
        qwen_model="qwen3.8-max",
    )
    rotated_secret = first.model_copy(update={"qwen_api_key": "second-secret"})
    changed_model = first.model_copy(update={"qwen_model": "qwen-next"})
    assert provider_circuit_key(first, "qwen") != provider_circuit_key(rotated_secret, "qwen")
    assert provider_circuit_key(first, "qwen") != provider_circuit_key(changed_model, "qwen")
    assert "first-secret" not in provider_circuit_key(first, "qwen")

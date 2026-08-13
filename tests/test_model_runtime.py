"""Model selection and probes expose evidence without leaking credentials."""

from __future__ import annotations

import asyncio
import sqlite3

from langchain_core.messages import AIMessage

from config.settings import Settings
from core.model_runtime import ModelCapabilityMonitor, ModelProbeStore, resolve_model_runtime
from usage.manager import UsageManager


def settings(tmp_path, **updates) -> Settings:
    values = {
        "_env_file": None,
        "llm_provider": "local",
        "bigbox_memory_dir": tmp_path,
        **updates,
    }
    return Settings(**values)


def test_explicit_provider_missing_credential_explains_local_fallback(tmp_path):
    resolution = resolve_model_runtime(settings(tmp_path, llm_provider="qwen"))

    assert resolution.effective_provider == "local"
    assert resolution.effective_model == "local-planner"
    assert resolution.configuration_state == "fallback"
    assert resolution.reason_code == "qwen_credential_missing"
    assert resolution.candidates == (
        {"provider": "qwen", "status": "skipped", "reason_code": "credential_missing"},
    )


def test_auto_reports_every_candidate_and_selects_openai(tmp_path):
    resolution = resolve_model_runtime(
        settings(tmp_path, llm_provider="auto", openai_api_key="openai-secret")
    )

    assert resolution.effective_provider == "openai"
    assert resolution.reason_code == "auto_selected_openai"
    assert [item["status"] for item in resolution.candidates] == ["skipped", "selected"]
    assert "openai-secret" not in str(resolution.to_dict())


def test_qwen_resolution_exposes_safe_endpoint_and_separate_decision_model(tmp_path):
    resolution = resolve_model_runtime(
        settings(
            tmp_path,
            llm_provider="qwen",
            qwen_api_key="qwen-secret",
            qwen_base_url="https://example.test/path?token=must-not-escape",
            qwen_model="qwen3.8-max",
            qwen_decision_model="qwen3.6-flash",
        )
    )

    assert resolution.endpoint == "https://example.test"
    assert resolution.effective_model == "qwen3.8-max"
    assert resolution.decision_model == "qwen3.6-flash"
    assert "must-not-escape" not in str(resolution.to_dict())
    assert "qwen-secret" not in str(resolution.to_dict())


def test_probe_fingerprint_changes_with_effective_runtime_parameters(tmp_path):
    base = settings(
        tmp_path,
        llm_provider="qwen",
        qwen_api_key="qwen-secret",
        qwen_base_url="https://example.test/v1",
        qwen_reasoning_effort="medium",
        qwen_temperature=0.6,
    )
    changed_path = base.model_copy(update={"qwen_base_url": "https://example.test/compat/v1"})
    changed_effort = base.model_copy(update={"qwen_reasoning_effort": "xhigh"})
    changed_temperature = base.model_copy(update={"qwen_temperature": 0.7})

    fingerprints = {
        resolve_model_runtime(candidate).fingerprint
        for candidate in (base, changed_path, changed_effort, changed_temperature)
    }

    assert len(fingerprints) == 4


def test_snapshot_is_local_only_and_does_not_construct_model(tmp_path):
    constructed = False

    def factory(_settings):
        nonlocal constructed
        constructed = True
        raise AssertionError("status reads must not construct a model")

    monitor = ModelCapabilityMonitor(tmp_path / "probes.sqlite", model_factory=factory)
    snapshot = monitor.snapshot(settings(tmp_path, llm_provider="auto"))

    assert snapshot["availability"] == "local"
    assert snapshot["last_probe"] is None
    assert constructed is False


def test_live_probe_records_usage_and_reloads_persisted_evidence(tmp_path):
    class Model:
        async def ainvoke(self, _messages):
            return AIMessage(
                content="OK",
                usage_metadata={"input_tokens": 3, "output_tokens": 1, "total_tokens": 4},
            )

    class DecisionModel:
        def with_structured_output(self, _schema, **_kwargs):
            return self

        async def ainvoke(self, _messages):
            return {
                "raw": AIMessage(
                    content="",
                    usage_metadata={
                        "input_tokens": 2,
                        "output_tokens": 1,
                        "total_tokens": 3,
                    },
                ),
                "parsed": {"ok": True},
                "parsing_error": None,
            }

    database = tmp_path / "probes.sqlite"
    usage = UsageManager(tmp_path / "usage.jsonl")
    configured = settings(tmp_path, llm_provider="qwen", qwen_api_key="secret-key")
    monitor = ModelCapabilityMonitor(
        database,
        model_factory=lambda _settings: Model(),
        decision_model_factory=lambda _settings: DecisionModel(),
    )

    result = asyncio.run(monitor.probe(configured, generation=7, usage=usage))
    reloaded = ModelCapabilityMonitor(database).snapshot(configured)

    assert result["results"]["decision"]["status"] == "available", result["results"]["decision"]
    assert result["status"] == "available", result
    assert result["reason_code"] == "all_model_paths_available"
    assert result["generation"] == 7
    assert reloaded["availability"] == "verified"
    assert reloaded["last_probe"]["generation"] == 7
    assert result["results"]["primary"]["model"] == configured.qwen_model
    assert result["results"]["decision"]["model"] == configured.qwen_decision_model
    assert reloaded["probes"]["decision"]["generation"] == 7
    kinds = usage.summary()["kinds"]
    assert kinds["model_probe_primary"]["input_tokens"] == 3
    assert kinds["model_probe_decision"]["input_tokens"] == 2


def test_failed_probe_is_classified_without_storing_error_or_secret_text(tmp_path):
    class AuthenticationError(Exception):
        pass

    class Model:
        async def ainvoke(self, _messages):
            raise AuthenticationError("secret-key server response must not persist")

    database = tmp_path / "probes.sqlite"
    configured = settings(tmp_path, llm_provider="qwen", qwen_api_key="secret-key")
    monitor = ModelCapabilityMonitor(
        database,
        model_factory=lambda _settings: Model(),
        decision_model_factory=lambda _settings: None,
    )

    result = asyncio.run(monitor.probe(configured, generation=2))

    assert result["status"] == "unavailable"
    assert result["reason_code"] == "authentication_failed"
    assert result["error_type"] == "AuthenticationError"
    persisted = database.read_bytes()
    assert b"secret-key" not in persisted
    assert b"server response" not in persisted


def test_probe_timeout_is_evidence_not_an_exception(tmp_path):
    class Model:
        async def ainvoke(self, _messages):
            raise TimeoutError("provider timeout detail")

    monitor = ModelCapabilityMonitor(
        tmp_path / "probes.sqlite",
        model_factory=lambda _settings: Model(),
        decision_model_factory=lambda _settings: None,
    )
    configured = settings(tmp_path, llm_provider="openai", openai_api_key="secret-key")

    result = asyncio.run(monitor.probe(configured, generation=3))

    assert result["status"] == "unavailable"
    assert result["reason_code"] == "probe_timeout"


def test_probe_history_is_bounded(tmp_path):
    store = ModelProbeStore(tmp_path / "probes.sqlite", keep=2)
    base = {
        "provider": "local",
        "model": "local-planner",
        "status": "available",
        "reason_code": "local_runtime_available",
        "error_type": None,
        "duration_ms": 0,
        "generation": 1,
    }
    for index in range(3):
        store.record("fingerprint", {**base, "checked_at": f"2026-01-01T00:00:0{index}Z"})

    with store._connect() as connection:
        count = connection.execute("SELECT COUNT(*) FROM model_probes").fetchone()[0]
    assert count == 2


def test_decision_probe_failure_marks_runtime_degraded(tmp_path):
    class PrimaryModel:
        async def ainvoke(self, _messages):
            return AIMessage(content="OK")

    class BrokenDecisionModel:
        def with_structured_output(self, _schema, **_kwargs):
            return self

        async def ainvoke(self, _messages):
            return {"raw": AIMessage(content="{}"), "parsed": None, "parsing_error": True}

    configured = settings(tmp_path, llm_provider="qwen", qwen_api_key="secret-key")
    monitor = ModelCapabilityMonitor(
        tmp_path / "probes.sqlite",
        model_factory=lambda _settings: PrimaryModel(),
        decision_model_factory=lambda _settings: BrokenDecisionModel(),
    )

    result = asyncio.run(monitor.probe(configured, generation=4))
    snapshot = monitor.snapshot(configured)

    assert result["status"] == "unavailable"
    assert result["reason_code"] == "structured_output_unavailable"
    assert result["results"]["primary"]["status"] == "available"
    assert result["results"]["decision"]["status"] == "unavailable"
    assert snapshot["availability"] == "degraded"


def test_probe_store_migrates_legacy_rows_to_primary_target(tmp_path):
    database = tmp_path / "legacy.sqlite"
    with sqlite3.connect(database) as connection:
        connection.execute(
            """CREATE TABLE model_probes (
                probe_id INTEGER PRIMARY KEY AUTOINCREMENT,
                fingerprint TEXT NOT NULL,
                checked_at TEXT NOT NULL,
                provider TEXT NOT NULL,
                model TEXT NOT NULL,
                status TEXT NOT NULL,
                reason_code TEXT NOT NULL,
                error_type TEXT,
                duration_ms INTEGER NOT NULL,
                generation INTEGER NOT NULL
            )"""
        )
        connection.execute(
            """INSERT INTO model_probes (
                fingerprint, checked_at, provider, model, status, reason_code,
                error_type, duration_ms, generation
            ) VALUES ('old', '2026-01-01T00:00:00Z', 'qwen', 'old-model',
                      'available', 'live_probe_succeeded', NULL, 1, 2)"""
        )

    store = ModelProbeStore(database)

    assert store.latest("old", "primary")["model"] == "old-model"
    assert store.latest("old", "decision") is None

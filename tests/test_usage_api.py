"""API coverage for usage stats/suggestions and long_context_ratio config."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient

from capabilities.manager import CapabilityManager
from config.settings import Settings
from web.app import create_app


def make_usage_client(tmp_path):
    settings = Settings(
        _env_file=None,
        llm_provider="local",
        memory_backend="local",
        bigbox_memory_dir=tmp_path / "data",
        usage_log_path=tmp_path / "usage.jsonl",
        goal_continuation_enabled=False,
    )
    capabilities = CapabilityManager(
        tmp_path / "capabilities.json",
        skill_roots=[],
        plugin_roots=[],
        managed_plugin_root=tmp_path / "plugins",
    )
    return TestClient(
        create_app(
            settings,
            env_path=tmp_path / ".env",
            capability_manager=capabilities,
        )
    )


def _seed_events(client, count=3):
    usage = client.app.state.container.runtime.usage
    now = datetime.now(UTC)
    for index in range(count):
        event = {
            "timestamp": (now - timedelta(minutes=index)).isoformat(),
            "provider": "qwen",
            "kind": "model",
            "success": index != 1,
            "duration_ms": 10 + index,
            "input_tokens": 5,
            "output_tokens": 2,
            "cached_tokens": 0,
            "policy": "balanced",
            "model_tier": "fast",
            "task_type": "conversation",
            "context_bucket": "short",
        }
        with usage.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(event, ensure_ascii=False) + "\n")


def test_usage_stats_endpoint_returns_window_structure(tmp_path):
    with make_usage_client(tmp_path) as client:
        _seed_events(client)
        response = client.get("/api/usage/stats")

    assert response.status_code == 200
    payload = response.json()
    assert set(payload["windows"]) == {"24h", "7d", "30d"}
    window = payload["windows"]["24h"]
    assert window["model_calls"] == 3
    assert window["total"]["calls"] == 3
    assert window["total"]["failures"] == 1
    assert window["by_tier"]["fast"]["calls"] == 3
    assert window["by_policy"]["balanced"]["calls"] == 3


def test_usage_suggestions_endpoint_reports_sample_shortage(tmp_path):
    with make_usage_client(tmp_path) as client:
        _seed_events(client)
        response = client.get("/api/usage/suggestions")

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "unavailable"
    assert payload["sample_size"] == 3
    assert payload["suggestions"] == []


def test_usage_endpoints_tolerate_empty_ledger(tmp_path):
    with make_usage_client(tmp_path) as client:
        stats = client.get("/api/usage/stats")
        suggestions = client.get("/api/usage/suggestions")
        legacy = client.get("/api/usage")

    assert stats.status_code == 200
    assert stats.json()["windows"]["24h"]["total"]["calls"] == 0
    assert suggestions.json()["status"] == "unavailable"
    assert legacy.status_code == 200
    assert legacy.json()["total_calls"] == 0


def test_model_config_accepts_long_context_ratio(tmp_path):
    with make_usage_client(tmp_path) as client:
        response = client.put(
            "/api/model-config",
            json={
                "provider": "local",
                "model": "local-planner",
                "reasoning_effort": "medium",
                "temperature": 0.2,
                "long_context_ratio": 0.8,
            },
        )
        config = client.get("/api/model-config")

    assert response.status_code == 200
    assert response.json()["status"] == "applied"
    assert config.json()["routing_long_context_ratio"] == 0.8
    env_text = (tmp_path / ".env").read_text(encoding="utf-8")
    assert "MODEL_ROUTING_LONG_CONTEXT_RATIO=0.8" in env_text


def test_model_config_rejects_out_of_range_long_context_ratio(tmp_path):
    with make_usage_client(tmp_path) as client:
        low = client.put(
            "/api/model-config",
            json={
                "provider": "local",
                "model": "local-planner",
                "reasoning_effort": "medium",
                "temperature": 0.2,
                "long_context_ratio": 0.05,
            },
        )
        high = client.put(
            "/api/model-config",
            json={
                "provider": "local",
                "model": "local-planner",
                "reasoning_effort": "medium",
                "temperature": 0.2,
                "long_context_ratio": 1.5,
            },
        )

    assert low.status_code == 422
    assert high.status_code == 422


def test_model_config_ratio_apply_failure_rolls_back(monkeypatch, tmp_path):
    env_path = tmp_path / ".env"
    env_path.write_text("ORIGINAL=value\n", encoding="utf-8")

    with make_usage_client(tmp_path) as client:
        container = client.app.state.container
        original_builder = container._build_runtime

        def fail_build(candidate_settings):
            if candidate_settings.model_routing_long_context_ratio == 0.9:
                raise RuntimeError("candidate secret must not escape")
            return original_builder(candidate_settings)

        monkeypatch.setattr(container, "_build_runtime", fail_build)
        response = client.put(
            "/api/model-config",
            json={
                "provider": "local",
                "model": "local-planner",
                "reasoning_effort": "medium",
                "temperature": 0.2,
                "long_context_ratio": 0.9,
            },
        )

    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "runtime_apply_failed"
    assert "candidate secret" not in response.text
    assert container.generation == 1
    assert container.settings.model_routing_long_context_ratio == 0.65
    assert env_path.read_text(encoding="utf-8") == "ORIGINAL=value\n"

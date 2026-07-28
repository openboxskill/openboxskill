from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from capabilities.manager import CapabilityManager
from config.settings import Settings
from core.graph import build_graph
from core.green_bottle import (
    GreenBottleConfirmationRequired,
    GreenBottleDiagnosisExpired,
    GreenBottleService,
)
from web.app import create_app


def make_settings(tmp_path: Path, **overrides) -> Settings:
    values = {
        "llm_provider": "local",
        "memory_backend": "local",
        "enable_mcp_tools": False,
        "enable_command_tools": False,
        "bigbox_memory_dir": tmp_path / "data",
        "usage_log_path": tmp_path / "usage.jsonl",
        **overrides,
    }
    return Settings(_env_file=None, **values)


def make_runtime(tmp_path: Path, **overrides):
    settings = make_settings(tmp_path, **overrides)
    capabilities = CapabilityManager(
        tmp_path / "capabilities.json",
        skill_roots=[],
        runtime_workspace=tmp_path,
    )
    return settings, build_graph(settings, capability_manager=capabilities)


def make_client(tmp_path: Path, **overrides) -> TestClient:
    settings = make_settings(tmp_path, **overrides)
    capabilities = CapabilityManager(
        tmp_path / "capabilities.json",
        skill_roots=[],
        runtime_workspace=tmp_path,
    )
    return TestClient(
        create_app(
            settings,
            env_path=tmp_path / ".env",
            capability_manager=capabilities,
        )
    )


def test_diagnose_is_read_only_and_reports_local_runtime(tmp_path):
    settings, runtime = make_runtime(tmp_path)
    service = GreenBottleService(settings)
    before = list(runtime.memory.knowledge_dir.glob("*.md"))

    result = service.diagnose(runtime, thread_id="thread-1")

    assert result["visual_state"] == "healthy"
    assert result["checks"]["provider"]["status"] == "ready"
    assert result["checks"]["provider"]["provider"] == "local"
    assert result["effects"]["boost"]["enabled"] is False
    assert result["effects"]["memory"]["enabled"] is False
    assert list(runtime.memory.knowledge_dir.glob("*.md")) == before
    runtime.action_ledger.close()


def test_diagnose_offers_memory_preview_from_substantive_thread(tmp_path):
    settings, runtime = make_runtime(tmp_path)
    runtime.context_engine.sessions.save(
        "thread-knowledge",
        [
            {
                "id": "user-1",
                "role": "user",
                "content": "小绿瓶的聚灵效果只作用于当前任务，并且必须在三十分钟后失效。",
            },
            {
                "id": "assistant-1",
                "role": "assistant",
                "content": "已确认：聚灵需要用户确认，默认持续三十分钟，并在药效玉简中展示到期时间。",
            },
        ],
    )
    service = GreenBottleService(settings)

    result = service.diagnose(runtime, thread_id="thread-knowledge")

    memory = result["effects"]["memory"]
    assert memory["enabled"] is True
    assert memory["requires_confirmation"] is True
    assert "聚灵" in memory["preview"]["content"]
    assert "三十分钟" in memory["preview"]["content"]
    runtime.action_ledger.close()


def test_heal_resumes_degraded_memory_once(tmp_path, monkeypatch):
    settings, runtime = make_runtime(tmp_path)
    starts = []
    monkeypatch.setattr(
        runtime.memory,
        "diagnostics",
        lambda: {
            "backend": "mempalace",
            "status": "degraded",
            "available": True,
            "queue": {"pending": 1, "processing": 0, "failed": 1, "completed": 2},
        },
    )
    monkeypatch.setattr(runtime.memory, "start", lambda: starts.append("start"))
    service = GreenBottleService(settings)
    diagnosis = service.diagnose(runtime, thread_id="thread-heal")

    first = service.apply(
        runtime,
        diagnosis_id=diagnosis["diagnosis_id"],
        effect="heal",
        confirmed=False,
    )
    repeated = service.apply(
        runtime,
        diagnosis_id=diagnosis["diagnosis_id"],
        effect="heal",
        confirmed=False,
    )

    assert starts == ["start"]
    assert first["action_id"] == repeated["action_id"]
    assert repeated["status"] == "succeeded"
    assert first["result"]["resumed_memory"] is True
    runtime.action_ledger.close()


def test_boost_requires_confirmation_and_expires(tmp_path):
    now = [1_000.0]
    settings, runtime = make_runtime(
        tmp_path,
        llm_provider="qwen",
        qwen_api_key="test-key",
    )
    service = GreenBottleService(
        settings,
        clock=lambda: now[0],
        boost_duration_seconds=60,
        provider_probe=lambda *_args: {
            "status": "ready",
            "severity": "ok",
            "reachable": True,
            "message": "Qwen 端点连接正常",
        },
    )
    diagnosis = service.diagnose(runtime, thread_id="thread-boost")

    with pytest.raises(GreenBottleConfirmationRequired):
        service.apply(
            runtime,
            diagnosis_id=diagnosis["diagnosis_id"],
            effect="boost",
            confirmed=False,
        )

    applied = service.apply(
        runtime,
        diagnosis_id=diagnosis["diagnosis_id"],
        effect="boost",
        confirmed=True,
    )

    assert applied["status"] == "succeeded"
    assert applied["result"]["reasoning_effort"] == "xhigh"
    assert applied["result"]["expires_at"] == 1_060.0
    assert settings.qwen_reasoning_effort == "xhigh"

    now[0] = 1_061.0
    assert service.expire_boost(active_runs=False) is True
    assert settings.qwen_reasoning_effort == "medium"
    runtime.action_ledger.close()


def test_diagnose_marks_unreachable_qwen_as_critical(tmp_path):
    settings, runtime = make_runtime(
        tmp_path,
        llm_provider="qwen",
        qwen_api_key="test-key",
    )
    service = GreenBottleService(
        settings,
        provider_probe=lambda *_args: {
            "status": "unavailable",
            "severity": "critical",
            "reachable": False,
            "message": "Qwen 端点无法连接",
        },
    )

    result = service.diagnose(runtime, thread_id="thread-provider-down")

    assert result["health_state"] == "critical"
    assert result["visual_state"] == "critical"
    assert result["checks"]["provider"]["reachable"] is False
    assert result["effects"]["boost"]["enabled"] is False
    assert "test-key" not in str(result)
    runtime.action_ledger.close()


def test_confirmed_memory_is_written_once(tmp_path):
    settings, runtime = make_runtime(tmp_path)
    runtime.context_engine.sessions.save(
        "thread-memory",
        [
            {
                "id": "user-1",
                "role": "user",
                "content": "Bigbox 的小绿瓶需要在模型掉线时继续打开，并明确说明没有改动任何数据。",
            },
            {
                "id": "assistant-1",
                "role": "assistant",
                "content": "这条约束会作为炼忆候选，确认后写入知识库，并保留 Action Ledger 记录。",
            },
        ],
    )
    service = GreenBottleService(settings)
    diagnosis = service.diagnose(runtime, thread_id="thread-memory")

    with pytest.raises(GreenBottleConfirmationRequired):
        service.apply(
            runtime,
            diagnosis_id=diagnosis["diagnosis_id"],
            effect="memory",
            confirmed=False,
        )

    first = service.apply(
        runtime,
        diagnosis_id=diagnosis["diagnosis_id"],
        effect="memory",
        confirmed=True,
    )
    repeated = service.apply(
        runtime,
        diagnosis_id=diagnosis["diagnosis_id"],
        effect="memory",
        confirmed=True,
    )
    files = list(runtime.memory.knowledge_dir.glob("*.md"))

    assert first["action_id"] == repeated["action_id"]
    assert len(files) == 1
    assert first["result"]["knowledge_file"] == files[0].name
    assert "模型掉线" in files[0].read_text(encoding="utf-8")
    runtime.action_ledger.close()


def test_expired_diagnosis_cannot_mutate_runtime(tmp_path):
    now = [50.0]
    settings, runtime = make_runtime(tmp_path)
    service = GreenBottleService(settings, clock=lambda: now[0], diagnosis_ttl_seconds=5)
    diagnosis = service.diagnose(runtime, thread_id="thread-expired")
    now[0] = 56.0

    with pytest.raises(GreenBottleDiagnosisExpired):
        service.apply(
            runtime,
            diagnosis_id=diagnosis["diagnosis_id"],
            effect="heal",
            confirmed=False,
        )

    runtime.action_ledger.close()


def test_green_bottle_api_requires_confirmation_and_hides_keys(tmp_path, monkeypatch):
    monkeypatch.setattr(
        GreenBottleService,
        "_probe_provider_endpoint",
        lambda self, *_args: {
            "status": "ready",
            "severity": "ok",
            "reachable": True,
            "message": "Qwen 端点连接正常",
        },
    )
    with make_client(
        tmp_path,
        llm_provider="qwen",
        qwen_api_key="super-secret-qwen-key",
    ) as client:
        diagnosed = client.post(
            "/api/green-bottle/diagnose",
            json={"thread_id": "thread-api"},
        )
        diagnosis_id = diagnosed.json()["diagnosis_id"]
        denied = client.post(
            "/api/green-bottle/apply",
            json={
                "diagnosis_id": diagnosis_id,
                "effect": "boost",
                "confirmed": False,
            },
        )
        applied = client.post(
            "/api/green-bottle/apply",
            json={
                "diagnosis_id": diagnosis_id,
                "effect": "boost",
                "confirmed": True,
            },
        )
        repeated = client.post(
            "/api/green-bottle/apply",
            json={
                "diagnosis_id": diagnosis_id,
                "effect": "boost",
                "confirmed": True,
            },
        )
        action = client.get(
            f"/api/green-bottle/actions/{applied.json()['action_id']}"
        )

    assert diagnosed.status_code == 200
    assert denied.status_code == 409
    assert applied.status_code == 200
    assert repeated.json()["action_id"] == applied.json()["action_id"]
    assert action.status_code == 200
    assert action.json()["status"] == "succeeded"
    combined = f"{diagnosed.text}{denied.text}{applied.text}{action.text}"
    assert "super-secret-qwen-key" not in combined


def test_green_bottle_api_rejects_unknown_records(tmp_path):
    with make_client(tmp_path) as client:
        apply_response = client.post(
            "/api/green-bottle/apply",
            json={
                "diagnosis_id": "missing",
                "effect": "heal",
                "confirmed": False,
            },
        )
        action_response = client.get("/api/green-bottle/actions/action_missing")

    assert apply_response.status_code == 404
    assert action_response.status_code == 404

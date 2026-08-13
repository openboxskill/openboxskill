"""Runtime generations preserve active work and roll back failed replacements."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field

import pytest

from config.settings import Settings
from web.runtime import (
    RunRegistry,
    RuntimeApplyError,
    RuntimeBusyError,
    RuntimeContainer,
)


class _Summarizer:
    enabled = False


@dataclass
class _FakeRuntime:
    name: str
    fail_start: bool = False
    starts: int = 0
    shutdowns: int = 0
    summary_scheduler: object | None = None
    summarizer: _Summarizer = field(default_factory=_Summarizer)

    async def astart(self) -> None:
        self.starts += 1
        if self.fail_start:
            raise RuntimeError("candidate failed")

    async def ashutdown(self) -> bool:
        self.shutdowns += 1
        return True


def _settings(tmp_path, *, model: str = "gpt-4o-mini") -> Settings:
    return Settings(
        _env_file=None,
        llm_provider="local",
        openai_model=model,
        memory_backend="local",
        bigbox_memory_dir=tmp_path / "data",
        goal_continuation_enabled=False,
    )


def test_runtime_container_applies_new_generation(monkeypatch, tmp_path):
    built: list[_FakeRuntime] = []

    def build(settings):
        runtime = _FakeRuntime(settings.openai_model)
        built.append(runtime)
        return runtime

    monkeypatch.setattr("web.runtime.build_graph", build)

    async def exercise():
        settings = _settings(tmp_path)
        container = RuntimeContainer(settings, RunRegistry())
        await container.start()
        committed: list[str] = []

        result = await container.apply_settings(
            settings.model_copy(update={"openai_model": "gpt-5"}),
            commit=lambda: committed.append("committed"),
            reason="model_config",
        )

        assert result["status"] == "applied"
        assert result["previous_generation"] == 1
        assert result["generation"] == 2
        assert committed == ["committed"]
        assert settings.openai_model == "gpt-5"
        assert container.runtime is built[1]
        assert built[0].shutdowns == 1
        assert built[1].starts == 1
        assert container.diagnostics()["phase"] == "ready"

    asyncio.run(exercise())


def test_runtime_container_skips_identical_settings(monkeypatch, tmp_path):
    built: list[_FakeRuntime] = []

    def build(settings):
        runtime = _FakeRuntime(settings.openai_model)
        built.append(runtime)
        return runtime

    monkeypatch.setattr("web.runtime.build_graph", build)

    async def exercise():
        settings = _settings(tmp_path)
        container = RuntimeContainer(settings, RunRegistry())
        await container.start()
        committed = False

        def commit():
            nonlocal committed
            committed = True

        result = await container.apply_settings(
            settings.model_copy(deep=True),
            commit=commit,
            reason="model_config",
        )

        assert result == {
            "status": "skipped",
            "reason": "unchanged",
            "generation": 1,
        }
        assert committed is False
        assert len(built) == 1
        assert built[0].shutdowns == 0

    asyncio.run(exercise())


def test_active_lease_rejects_config_change_without_stopping_run(monkeypatch, tmp_path):
    runtimes: list[_FakeRuntime] = []

    def build(settings):
        runtime = _FakeRuntime(settings.openai_model)
        runtimes.append(runtime)
        return runtime

    monkeypatch.setattr("web.runtime.build_graph", build)

    async def exercise():
        settings = _settings(tmp_path)
        container = RuntimeContainer(settings, RunRegistry())
        await container.start()
        lease = await container.acquire_runtime()

        with pytest.raises(RuntimeBusyError) as exc_info:
            await container.apply_settings(
                settings.model_copy(update={"openai_model": "gpt-5"}),
                commit=lambda: pytest.fail("busy config must not be committed"),
                reason="model_config",
            )

        assert exc_info.value.active_leases == 1
        assert settings.openai_model == "gpt-4o-mini"
        assert runtimes[0].shutdowns == 0
        assert container.generation == 1
        await container.release_runtime(lease)

    asyncio.run(exercise())


def test_failed_candidate_restores_old_configuration_runtime(monkeypatch, tmp_path):
    runtimes: list[_FakeRuntime] = []

    def build(settings):
        runtime = _FakeRuntime(
            settings.openai_model,
            fail_start=settings.openai_model == "broken",
        )
        runtimes.append(runtime)
        return runtime

    monkeypatch.setattr("web.runtime.build_graph", build)

    async def exercise():
        settings = _settings(tmp_path)
        container = RuntimeContainer(settings, RunRegistry())
        await container.start()

        with pytest.raises(RuntimeApplyError) as exc_info:
            await container.apply_settings(
                settings.model_copy(update={"openai_model": "broken"}),
                commit=lambda: pytest.fail("failed runtime must not be committed"),
                reason="model_config",
            )

        assert exc_info.value.stage == "start"
        assert settings.openai_model == "gpt-4o-mini"
        assert container.generation == 1
        assert len(runtimes) == 3
        old_runtime, candidate, restored_runtime = runtimes
        assert old_runtime.shutdowns == 1
        assert candidate.starts == 1
        assert candidate.shutdowns == 1
        assert restored_runtime.name == "gpt-4o-mini"
        assert restored_runtime.starts == 1
        assert container.runtime is restored_runtime
        diagnostics = container.diagnostics()
        assert diagnostics["phase"] == "ready"
        assert diagnostics["last_transition"]["status"] == "rolled_back"

    asyncio.run(exercise())


def test_failed_candidate_build_restores_old_runtime_without_resource_overlap(
    monkeypatch,
    tmp_path,
):
    runtimes: list[_FakeRuntime] = []

    def build(settings):
        if settings.openai_model == "broken-build":
            raise RuntimeError("candidate build failed")
        runtime = _FakeRuntime(settings.openai_model)
        runtimes.append(runtime)
        return runtime

    monkeypatch.setattr("web.runtime.build_graph", build)

    async def exercise():
        settings = _settings(tmp_path)
        container = RuntimeContainer(settings, RunRegistry())
        await container.start()

        with pytest.raises(RuntimeApplyError) as exc_info:
            await container.apply_settings(
                settings.model_copy(update={"openai_model": "broken-build"}),
                commit=lambda: pytest.fail("failed build must not be committed"),
                reason="model_config",
            )

        assert exc_info.value.stage == "build"
        assert settings.openai_model == "gpt-4o-mini"
        assert container.generation == 1
        assert len(runtimes) == 2
        old_runtime, restored_runtime = runtimes
        assert old_runtime.shutdowns == 1
        assert restored_runtime.starts == 1
        assert container.runtime is restored_runtime
        assert container.diagnostics()["last_transition"]["status"] == "rolled_back"

    asyncio.run(exercise())


def test_reset_is_deferred_until_last_runtime_lease_finishes(monkeypatch, tmp_path):
    runtimes: list[_FakeRuntime] = []

    def build(settings):
        runtime = _FakeRuntime(f"runtime-{len(runtimes) + 1}")
        runtimes.append(runtime)
        return runtime

    monkeypatch.setattr("web.runtime.build_graph", build)

    async def exercise():
        settings = _settings(tmp_path)
        container = RuntimeContainer(settings, RunRegistry())
        await container.start()
        lease = await container.acquire_runtime()

        result = await container.reset(reason="capabilities_changed")

        assert result == {
            "status": "deferred",
            "reason": "capabilities_changed",
            "generation": 1,
            "active_leases": 1,
        }
        assert runtimes[0].shutdowns == 0
        assert container.diagnostics()["pending_rebuild"] is True

        await container.release_runtime(lease)

        assert runtimes[0].shutdowns == 1
        assert runtimes[1].starts == 1
        assert container.runtime is runtimes[1]
        assert container.generation == 2
        assert container.diagnostics()["pending_rebuild"] is False

    asyncio.run(exercise())


def test_run_registry_keeps_runtime_generation_with_live_run():
    registry = RunRegistry()
    runtime = object()

    registry.register(
        "run-1",
        asyncio.Event(),
        runtime=runtime,
        generation=7,
    )

    assert registry.runtime_for("run-1") is runtime
    assert registry.generation_for("run-1") == 7
    assert registry.active_runtimes() == [runtime]
    registry.pop("run-1")
    assert registry.runtime_for("run-1") is None

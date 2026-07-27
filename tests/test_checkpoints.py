"""Verify durable, run-scoped LangGraph checkpoints and lifecycle cleanup."""

from __future__ import annotations

import asyncio

import pytest
from langgraph.checkpoint.base import empty_checkpoint

from config.settings import Settings
from core import verifier as verifier_module
from core.agent import BaseAgent
from core.checkpoints import CheckpointRuntime
from core.final_response import FinalResponseComposer
from core.graph import build_graph


def test_checkpoint_runtime_async_put_get_and_shutdown(tmp_path):
    path = tmp_path / "checkpoints.sqlite"
    runtime = CheckpointRuntime(path)

    async def exercise():
        saver = await runtime.start()
        assert saver is not None
        config = {
            "configurable": {
                "thread_id": "thread:run",
                "checkpoint_ns": "",
            }
        }
        checkpoint = empty_checkpoint()
        checkpoint["channel_values"] = {"answer": 42}
        await saver.aput(
            config,
            checkpoint,
            {"source": "input", "step": -1, "parents": {}},
            {},
        )
        restored = await saver.aget(config)
        assert restored["channel_values"]["answer"] == 42
        await runtime.shutdown()

    asyncio.run(exercise())

    assert path.is_file()
    renamed = path.with_suffix(".closed")
    path.replace(renamed)
    renamed.replace(path)


def test_disabled_checkpoint_runtime_creates_no_file(tmp_path):
    path = tmp_path / "disabled.sqlite"
    runtime = CheckpointRuntime(path, enabled=False)

    async def exercise():
        assert await runtime.start() is None
        assert await runtime.prune(14, 20) == 0
        await runtime.shutdown()

    asyncio.run(exercise())
    assert not path.exists()


def test_retention_keeps_latest_runs_per_conversation(tmp_path):
    runtime = CheckpointRuntime(tmp_path / "checkpoints.sqlite")

    async def exercise():
        for index in range(3):
            await runtime.record_run(
                checkpoint_thread_id=f"thread:run-{index}",
                conversation_thread_id="thread",
                run_id=f"run-{index}",
                status="complete",
            )
            await asyncio.sleep(0.002)
        assert await runtime.prune(14, 1) == 2
        assert await runtime.get_status("thread:run-2") is not None
        assert await runtime.get_status("thread:run-0") is None
        await runtime.shutdown()

    asyncio.run(exercise())


def test_graph_checkpoint_state_excludes_runtime_objects(tmp_path):
    runtime = build_graph(
        Settings(
            _env_file=None,
            llm_provider="local",
            bigbox_memory_dir=tmp_path / "data",
        )
    )
    runtime.invoke(
        "分析计划",
        thread_id="thread",
        run_id="run",
        progress_callback=lambda _event: None,
    )
    loop = runtime._sync_loop
    assert loop is not None
    item = asyncio.run_coroutine_threadsafe(
        runtime.checkpoints.saver.aget_tuple(
            {"configurable": {"thread_id": "thread:run"}}
        ),
        loop,
    ).result()

    values = item.checkpoint["channel_values"]
    for forbidden in (
        "progress_callback",
        "approval_broker",
        "cancellation_event",
        "run_id",
    ):
        assert forbidden not in values
    runtime.shutdown()


def test_node_boundary_failure_resumes_without_repeating_specialist(
    monkeypatch,
    tmp_path,
):
    original_arun = BaseAgent.arun
    specialist_calls = 0

    async def counted_arun(self, *args, **kwargs):
        nonlocal specialist_calls
        specialist_calls += 1
        return await original_arun(self, *args, **kwargs)

    original_verify = verifier_module.verify_execution
    fail_once = True

    def crashing_verify(*args, **kwargs):
        nonlocal fail_once
        if fail_once:
            fail_once = False
            raise RuntimeError("verifier crashed")
        return original_verify(*args, **kwargs)

    monkeypatch.setattr(BaseAgent, "arun", counted_arun)
    monkeypatch.setattr(verifier_module, "verify_execution", crashing_verify)
    runtime = build_graph(
        Settings(
            _env_file=None,
            llm_provider="local",
            bigbox_memory_dir=tmp_path / "data",
        )
    )
    try:
        with pytest.raises(RuntimeError, match="verifier crashed"):
            runtime.invoke(
                "分析方案",
                thread_id="resume-thread",
                run_id="resume-run",
            )
        loop = runtime._sync_loop
        assert loop is not None
        status = asyncio.run_coroutine_threadsafe(
            runtime.checkpoints.get_status("resume-thread:resume-run"),
            loop,
        ).result()
        assert status["status"] == "recoverable"
        assert status["last_node"]

        state = runtime.invoke(
            "分析方案",
            thread_id="resume-thread",
            run_id="resume-run",
        )
        assert state["verification"]["status"] == "complete"
        assert specialist_calls == 1
    finally:
        runtime.shutdown()


def test_final_response_failure_resumes_without_repeating_specialist(
    monkeypatch,
    tmp_path,
):
    original_arun = BaseAgent.arun
    original_compose = FinalResponseComposer.compose
    specialist_calls = 0
    fail_once = True

    async def counted_arun(self, *args, **kwargs):
        nonlocal specialist_calls
        specialist_calls += 1
        return await original_arun(self, *args, **kwargs)

    async def crashing_compose(self, **kwargs):
        nonlocal fail_once
        if fail_once:
            fail_once = False
            raise RuntimeError("final response crashed")
        return await original_compose(self, **kwargs)

    monkeypatch.setattr(BaseAgent, "arun", counted_arun)
    monkeypatch.setattr(FinalResponseComposer, "compose", crashing_compose)
    runtime = build_graph(
        Settings(
            _env_file=None,
            llm_provider="local",
            bigbox_memory_dir=tmp_path / "data",
        )
    )
    try:
        with pytest.raises(RuntimeError, match="final response crashed"):
            runtime.invoke(
                "分析方案",
                thread_id="response-resume",
                run_id="response-run",
            )
        assert specialist_calls == 1

        events = []
        state = runtime.invoke(
            "分析方案",
            thread_id="response-resume",
            run_id="response-run",
            progress_callback=events.append,
        )
        assert specialist_calls == 1
        assert state["final_response"]["content"]
        assert sum(event["type"] == "assistant_delta" for event in events) == 1
    finally:
        runtime.shutdown()


def test_new_run_does_not_inherit_old_verification(tmp_path):
    runtime = build_graph(
        Settings(
            _env_file=None,
            llm_provider="local",
            bigbox_memory_dir=tmp_path / "data",
        )
    )
    try:
        first = runtime.invoke("写计划", thread_id="thread", run_id="run-1")
        second = runtime.invoke("聊聊天", thread_id="thread", run_id="run-2")
        assert first["verification"]["status"] == "complete"
        assert second["verification"]["status"] == "complete"
        assert second["iteration"] == 1
        assert second["execution_trace"][0]["iteration"] == 1
    finally:
        runtime.shutdown()

"""Exercise SSE backpressure and live-run cleanup independently of HTTP timing."""

from __future__ import annotations

import asyncio
from threading import Event

from config.settings import Settings
from web.runtime import RunRegistry, RuntimeContainer
from web.sse import SseEventBuffer


def test_sse_buffer_bounds_and_coalesces_ordinary_events():
    async def exercise():
        buffer = SseEventBuffer(max_events=2)
        for index in range(100):
            buffer.offer({"type": "tool_started", "index": index})
        buffer.offer({"type": "approval_required", "approval_id": "important"})
        buffer.offer({"type": "_workflow_finished"})

        assert buffer.ordinary_size == 2
        ordinary = [await buffer.get(), await buffer.get()]
        assert ordinary == [
            {"type": "tool_started", "index": 0},
            {"type": "tool_started", "index": 99},
        ]
        assert (await buffer.get())["approval_id"] == "important"
        assert (await buffer.get())["type"] == "_workflow_finished"
        assert buffer.ordinary_size == 0

    asyncio.run(exercise())


def test_sse_buffer_never_drops_final_response_events():
    async def exercise():
        buffer = SseEventBuffer(max_events=1)
        buffer.offer({"type": "tool_started", "index": 0})
        buffer.offer({"type": "assistant_message_started", "message_id": "answer"})
        buffer.offer({"type": "assistant_delta", "message_id": "answer", "delta": "ok"})
        buffer.offer({"type": "assistant_message_finished", "message_id": "answer"})

        assert (await buffer.get())["type"] == "tool_started"
        assert (await buffer.get())["type"] == "assistant_message_started"
        assert (await buffer.get())["type"] == "assistant_delta"
        assert (await buffer.get())["type"] == "assistant_message_finished"

    asyncio.run(exercise())


def test_run_registry_cancels_and_reaps_all_tasks():
    async def exercise():
        registry = RunRegistry()
        cancellation = Event()
        started = asyncio.Event()

        async def wait_forever():
            started.set()
            await asyncio.Event().wait()

        registry.register("run-1", cancellation)
        task = asyncio.create_task(wait_forever())
        registry.bind_task("run-1", task)
        await started.wait()
        await registry.cancel_all(1)

        assert cancellation.is_set()
        assert task.done()
        assert registry.runs == {}

    asyncio.run(exercise())


def test_runtime_container_bounds_background_summary_shutdown(tmp_path):
    async def exercise():
        settings = Settings(
            _env_file=None,
            llm_provider="local",
            bigbox_memory_dir=tmp_path / "data",
            summary_shutdown_timeout_seconds=0.1,
        )
        container = RuntimeContainer(settings, RunRegistry())
        started = asyncio.Event()

        async def wait_forever():
            started.set()
            await asyncio.Event().wait()
            return True

        task = asyncio.create_task(wait_forever())
        container._background_tasks.add(task)
        task.add_done_callback(container._summary_finished)
        await started.wait()
        await container._drain_background_tasks()
        await asyncio.sleep(0)

        assert task.cancelled()
        assert container._background_tasks == set()

    asyncio.run(exercise())


def test_runtime_container_tracks_summarizer_tasks(monkeypatch, tmp_path):
    calls = []

    class Summarizer:
        enabled = True

        async def update(self, thread_id):
            await asyncio.sleep(0)
            calls.append(thread_id)
            return True

    class Runtime:
        def __init__(self):
            self.summarizer = Summarizer()
            self.summary_scheduler = None

    runtime = Runtime()
    monkeypatch.setattr("web.runtime.build_graph", lambda _settings: runtime)

    async def exercise():
        container = RuntimeContainer(
            Settings(
                _env_file=None,
                llm_provider="local",
                bigbox_memory_dir=tmp_path / "data",
            ),
            RunRegistry(),
        )
        container.schedule_summary("thread")
        assert len(container._background_tasks) == 1
        await container._drain_background_tasks()
        await asyncio.sleep(0)
        assert container._background_tasks == set()

    asyncio.run(exercise())
    assert calls == ["thread"]

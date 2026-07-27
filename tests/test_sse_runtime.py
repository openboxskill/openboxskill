"""Exercise SSE backpressure and live-run cleanup independently of HTTP timing."""

from __future__ import annotations

import asyncio
from threading import Event

from web.runtime import RunRegistry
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

from __future__ import annotations

import asyncio

from config.settings import Settings
from context.message_queue import MessageQueue
from core.graph import AgentGraph
from web.runtime import RunRegistry, RuntimeContainer


def test_runtime_goal_round_is_serial_auto_denied_and_drains_user_queue(
    monkeypatch,
    tmp_path,
):
    seen: dict[str, object] = {}
    queue = MessageQueue()
    invoked: asyncio.Event | None = None

    async def fake_ainvoke(
        self,
        prompt,
        *,
        thread_id,
        incoming_messages,
        run_id,
        approval_broker,
        **_kwargs,
    ):
        seen.update(
            prompt=prompt,
            incoming=incoming_messages[0],
            run_id=run_id,
            approval_mode=approval_broker.mode,
        )
        assert queue.is_active(thread_id) is True
        queue.enqueue(thread_id, {"message": "user follow-up", "attachments": []})
        self.goal_store.record_run(
            thread_id,
            run_id=run_id,
            status="incomplete",
            evidence=[],
        )
        self.goal_store.record_audit(
            thread_id,
            run_id=run_id,
            decision="continue",
            reason="more work",
            progress_sha256="runtime-round-1",
            evidence=[],
            continuation_delay_seconds=30,
        )
        assert invoked is not None
        invoked.set()
        return {"final_result": {"status": "incomplete"}}

    monkeypatch.setattr(AgentGraph, "ainvoke", fake_ainvoke)

    async def exercise():
        nonlocal invoked
        invoked = asyncio.Event()
        settings = Settings(
            _env_file=None,
            llm_provider="local",
            memory_backend="local",
            bigbox_memory_dir=tmp_path / "data",
            goal_continuation_enabled=True,
            goal_continuation_poll_seconds=0.1,
        )
        registry = RunRegistry()
        container = RuntimeContainer(settings, registry, message_queue=queue)
        drained: list[str] = []

        async def queued_handler(**message):
            drained.append(message["message"])
            return {}

        container.set_queued_message_handler(queued_handler)
        await container.start()
        container.runtime.goal_store.create(
            "thread",
            "finish the durable task",
            initial_delay_seconds=0,
        )
        await asyncio.wait_for(invoked.wait(), timeout=3)
        current = container.runtime.goal_store.current("thread")
        assert current is not None
        assert current["continuation_status"] == "queued"
        assert queue.is_active("thread") is False
        assert queue.peek("thread") == []
        assert registry.runs == {}
        await container.shutdown()
        return drained

    assert asyncio.run(exercise()) == ["user follow-up"]
    assert seen["approval_mode"] == "auto_deny"
    assert seen["incoming"]["goal_continuation"] is True
    assert str(seen["prompt"]).startswith("继续推进长期目标：")


def test_runtime_goal_round_defers_while_task_is_busy(monkeypatch, tmp_path):
    async def must_not_run(*_args, **_kwargs):
        raise AssertionError("busy goal must not invoke the graph")

    monkeypatch.setattr(AgentGraph, "ainvoke", must_not_run)

    async def exercise():
        settings = Settings(
            _env_file=None,
            llm_provider="local",
            memory_backend="local",
            bigbox_memory_dir=tmp_path / "data",
            goal_continuation_enabled=False,
        )
        queue = MessageQueue()
        container = RuntimeContainer(settings, RunRegistry(), message_queue=queue)
        await container.start()
        container.runtime.goal_store.create(
            "busy-thread",
            "wait for user run",
            initial_delay_seconds=0,
        )
        queue.begin_run("busy-thread")

        assert await container.goal_continuation_worker.run_due() == 1
        current = container.runtime.goal_store.current("busy-thread")
        assert current is not None
        assert current["continuation_status"] == "deferred"
        assert current["continuation_run_id"] is None
        assert queue.is_active("busy-thread") is True
        assert container.runtime.goal_store.events(current["goal_id"])[-1][
            "payload"
        ]["reason"] == "thread_busy"

        assert queue.finish_run("busy-thread") is None
        await container.shutdown()

    asyncio.run(exercise())

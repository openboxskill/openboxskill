from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

from config.settings import Settings
from context.message_queue import MessageQueue
from core.graph import AgentGraph
from web.runtime import RunRegistry, RuntimeContainer


def _create_due(container: RuntimeContainer, now: datetime):
    automation = container.automation_store.create(
        name="serialized",
        prompt="run safely",
        thread_id="automation-thread",
        schedule={"kind": "once", "at": (now + timedelta(seconds=1)).isoformat()},
        timezone="UTC",
        now=now,
    )
    container.automation_store.trigger_now(automation["automation_id"], now=now)
    return automation


def test_automation_owns_task_registers_run_and_drains_user_queue(monkeypatch, tmp_path):
    queue = MessageQueue()
    seen: dict[str, object] = {}

    async def fake_ainvoke(
        self,
        prompt,
        *,
        thread_id,
        incoming_messages,
        run_id,
        approval_broker,
        cancellation_event,
        **_kwargs,
    ):
        seen.update(
            prompt=prompt,
            incoming=incoming_messages[0],
            run_id=run_id,
            approval_mode=approval_broker.mode,
            cancellation_event=cancellation_event,
        )
        assert queue.is_active(thread_id) is True
        queue.enqueue(thread_id, {"message": "queued by user", "attachments": []})
        return {"final_result": {"status": "success", "result": "done"}}

    monkeypatch.setattr(AgentGraph, "ainvoke", fake_ainvoke)

    async def exercise():
        settings = Settings(
            _env_file=None,
            llm_provider="local",
            memory_backend="local",
            bigbox_memory_dir=tmp_path / "data",
            goal_continuation_enabled=False,
        )
        registry = RunRegistry()
        container = RuntimeContainer(settings, registry, message_queue=queue)
        drained: list[str] = []

        async def queued_handler(**message):
            drained.append(message["message"])
            return {}

        container.set_queued_message_handler(queued_handler)
        await container.start()
        automation = _create_due(container, datetime.now(UTC))
        assert await asyncio.wait_for(
            container.automation_scheduler.run_due(), timeout=3
        ) == 1
        run = container.automation_store.runs(automation["automation_id"])[0]
        assert run["status"] == "succeeded"
        assert queue.is_active("automation-thread") is False
        assert queue.peek("automation-thread") == []
        assert registry.runs == {}
        await asyncio.wait_for(container.shutdown(), timeout=3)
        return drained, run

    drained, run = asyncio.run(exercise())
    assert drained == ["queued by user"]
    assert seen["run_id"] == run["execution_id"]
    assert seen["approval_mode"] == "auto_deny"
    assert seen["incoming"]["automation_id"]
    assert seen["cancellation_event"] is not None


def test_automation_defers_when_same_task_is_owned(monkeypatch, tmp_path):
    async def must_not_run(*_args, **_kwargs):
        raise AssertionError("busy automation must not invoke the graph")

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
        automation = _create_due(container, datetime.now(UTC))
        queue.begin_run("automation-thread")
        assert await container.automation_scheduler.run_due() == 1
        run = container.automation_store.runs(automation["automation_id"])[0]
        current = container.automation_store.get(automation["automation_id"])
        assert run["status"] == "deferred"
        assert current["retry_count"] == 0
        assert queue.is_active("automation-thread") is True
        assert queue.finish_run("automation-thread") is None
        await container.shutdown()

    asyncio.run(exercise())


def test_cancelling_one_automation_run_does_not_stop_scheduler(monkeypatch, tmp_path):
    started = asyncio.Event()
    should_block = True

    async def fake_ainvoke(self, _prompt, *, run_id, **_kwargs):
        nonlocal should_block
        if should_block:
            started.set()
            await asyncio.Event().wait()
        return {"final_result": {"status": "success", "result": run_id}}

    monkeypatch.setattr(AgentGraph, "ainvoke", fake_ainvoke)

    async def exercise():
        nonlocal should_block
        settings = Settings(
            _env_file=None,
            llm_provider="local",
            memory_backend="local",
            bigbox_memory_dir=tmp_path / "data",
            goal_continuation_enabled=False,
        )
        queue = MessageQueue()
        registry = RunRegistry()
        container = RuntimeContainer(settings, registry, message_queue=queue)
        container.set_queued_message_handler(lambda **_message: asyncio.sleep(0, result={}))
        now = datetime.now(UTC)
        first = _create_due(container, now)
        running = asyncio.create_task(container.automation_scheduler.run_due())
        await asyncio.wait_for(started.wait(), timeout=2)
        first_run = container.automation_store.runs(first["automation_id"])[0]
        assert registry.cancel(first_run["execution_id"]) is True
        await asyncio.wait_for(running, timeout=2)
        assert container.automation_store.run(first_run["run_id"])["status"] == "cancelled"
        container.automation_store.set_enabled(first["automation_id"], False)

        should_block = False
        second = container.automation_store.create(
            name="second",
            prompt="continue scheduler",
            thread_id="second-thread",
            schedule={
                "kind": "once",
                "at": (now + timedelta(seconds=1)).isoformat(),
            },
            timezone="UTC",
            now=now,
        )
        container.automation_store.trigger_now(second["automation_id"], now=now)
        assert await asyncio.wait_for(
            container.automation_scheduler.run_due(), timeout=3
        ) == 1
        second_run = container.automation_store.runs(second["automation_id"])[0]
        assert second_run["status"] == "succeeded"
        await asyncio.wait_for(container.shutdown(), timeout=3)

    asyncio.run(exercise())


def test_final_scheduled_success_archives_session_but_manual_run_does_not(
    monkeypatch, tmp_path
):
    async def fake_ainvoke(self, _prompt, **_kwargs):
        sessions = self.context_engine.sessions
        thread_id = _kwargs["thread_id"]
        sessions.save(thread_id, [{"role": "assistant", "content": "done"}], {})
        return {"final_result": {"status": "success", "result": "done"}}

    monkeypatch.setattr(AgentGraph, "ainvoke", fake_ainvoke)

    async def exercise():
        settings = Settings(
            _env_file=None, llm_provider="local", memory_backend="local",
            bigbox_memory_dir=tmp_path / "data", goal_continuation_enabled=False,
        )
        queue = MessageQueue()
        container = RuntimeContainer(settings, RunRegistry(), message_queue=queue)
        container.set_queued_message_handler(
            lambda **_message: asyncio.sleep(0, result={})
        )
        now = datetime.now(UTC)
        scheduled = container.automation_store.create(
            name="scheduled", prompt="done", thread_id="scheduled-archive",
            schedule={"kind": "once", "at": (now + timedelta(seconds=1)).isoformat()},
            timezone="UTC", archive_on_success=True, now=now,
        )
        container.automation_store.create(
            name="manual", prompt="done", thread_id="manual-no-archive",
            schedule={"kind": "once", "at": (now + timedelta(days=1)).isoformat()},
            timezone="UTC", archive_on_success=True, now=now,
        )
        manual = next(
            item for item in container.automation_store.list()
            if item["thread_id"] == "manual-no-archive"
        )
        container.automation_store.trigger_now(manual["automation_id"], now=now)
        await container.automation_scheduler.run_due(automation_id=manual["automation_id"])
        await container.automation_scheduler.run_due(now=now + timedelta(seconds=1))
        sessions = container.runtime.context_engine.sessions
        results = (
            sessions.load(scheduled["thread_id"])["metadata"]["archived"],
            sessions.load(manual["thread_id"])["metadata"]["archived"],
            container.automation_store.runs(scheduled["automation_id"])[0],
        )
        await container.shutdown()
        return results

    scheduled_archived, manual_archived, run = asyncio.run(exercise())
    assert scheduled_archived is True
    assert manual_archived is False
    assert run["archive_status"] == "succeeded"

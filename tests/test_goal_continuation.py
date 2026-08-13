from __future__ import annotations

import asyncio

from core.goal_continuation import GoalContinuationWorker
from core.goals import GoalStore


def test_worker_claims_one_due_goal_and_commits_next_round(tmp_path):
    store = GoalStore(tmp_path / "goals.sqlite")
    created = store.create("thread", "finish", initial_delay_seconds=0)
    calls: list[str] = []

    async def execute(goal):
        calls.append(goal["continuation_run_id"])
        store.record_audit(
            goal["thread_id"],
            run_id=goal["continuation_run_id"],
            decision="continue",
            reason="more work",
            progress_sha256="round-1",
            evidence=[],
            continuation_delay_seconds=30,
        )

    worker = GoalContinuationWorker(store_provider=lambda: store, execute=execute)
    assert asyncio.run(worker.run_due()) == 1

    current = store.current("thread")
    assert current is not None
    assert current["goal_id"] == created["goal_id"]
    assert current["continuation_status"] == "queued"
    assert current["continuation_run_id"] is None
    assert len(calls) == 1
    store.close()


def test_worker_failure_durably_defers_matching_claim(tmp_path):
    store = GoalStore(tmp_path / "goals.sqlite")
    store.create("thread", "finish", initial_delay_seconds=0)

    async def execute(_goal):
        raise RuntimeError("temporary")

    worker = GoalContinuationWorker(
        store_provider=lambda: store,
        execute=execute,
        failure_delay_seconds=30,
    )
    assert asyncio.run(worker.run_due()) == 1

    current = store.current("thread")
    assert current is not None
    assert current["continuation_status"] == "deferred"
    assert current["continuation_run_id"] is None
    events = store.events(current["goal_id"])
    assert events[-1]["event_type"] == "continuation_deferred"
    assert events[-1]["payload"]["reason"] == "RuntimeError"
    store.close()

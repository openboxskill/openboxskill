"""Lifecycle-owned scheduler for durable Goal continuation claims."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

from core.goals import GoalStore


class GoalContinuationWorker:
    """Claim active goals and execute one bounded round through the normal graph."""

    def __init__(
        self,
        store_provider: Callable[[], GoalStore],
        execute: Callable[[dict[str, Any]], Awaitable[None]],
        *,
        poll_seconds: float = 2.0,
        lease_seconds: float = 300.0,
        failure_delay_seconds: float = 5.0,
        max_concurrency: int = 2,
    ) -> None:
        self.store_provider = store_provider
        self.execute = execute
        self.poll_seconds = max(0.1, poll_seconds)
        self.lease_seconds = max(10.0, lease_seconds)
        self.failure_delay_seconds = max(0.1, failure_delay_seconds)
        self.max_concurrency = max(1, min(max_concurrency, 4))
        self._task: asyncio.Task[None] | None = None
        self._stopping = asyncio.Event()

    def configure(
        self,
        *,
        poll_seconds: float,
        lease_seconds: float,
        failure_delay_seconds: float,
    ) -> None:
        """Apply validated runtime settings without replacing durable state."""
        self.poll_seconds = max(0.1, poll_seconds)
        self.lease_seconds = max(10.0, lease_seconds)
        self.failure_delay_seconds = max(0.1, failure_delay_seconds)

    def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self.store_provider().recover_continuations()
        self._stopping.clear()
        self._task = asyncio.create_task(self._loop(), name="bigbox-goal-continuations")

    async def stop(self) -> None:
        self._stopping.set()
        task = self._task
        self._task = None
        if task is None:
            return
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    async def run_due(self) -> int:
        store = self.store_provider()
        claimed = await asyncio.to_thread(
            store.claim_due_continuations,
            lease_seconds=self.lease_seconds,
            limit=self.max_concurrency,
        )
        if not claimed:
            return 0
        await asyncio.gather(*(self._run_one(goal) for goal in claimed))
        return len(claimed)

    async def _run_one(self, goal: dict[str, Any]) -> None:
        try:
            await self.execute(goal)
        except asyncio.CancelledError:
            self._defer_if_current(goal, "worker_stopped")
            raise
        except Exception as exc:  # noqa: BLE001 - durable retry boundary
            self._defer_if_current(goal, f"{type(exc).__name__}")

    def _defer_if_current(self, goal: dict[str, Any], reason: str) -> None:
        try:
            self.store_provider().defer_continuation(
                goal["goal_id"],
                goal["continuation_run_id"],
                delay_seconds=self.failure_delay_seconds,
                reason=reason,
            )
        except Exception:  # noqa: BLE001 - shutdown may already have closed the store
            return

    async def _loop(self) -> None:
        while not self._stopping.is_set():
            await self.run_due()
            try:
                await asyncio.wait_for(self._stopping.wait(), timeout=self.poll_seconds)
            except TimeoutError:
                continue

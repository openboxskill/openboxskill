"""Process-local control handles for durable child-agent executions."""

from __future__ import annotations

import asyncio
from concurrent.futures import Future
from dataclasses import dataclass
from threading import Lock


@dataclass(slots=True)
class _LiveSubagent:
    task: asyncio.Task[object]
    loop: asyncio.AbstractEventLoop
    resume_gate: asyncio.Event


class SubagentControlRegistry:
    """Signal one live child without treating process-local handles as state."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._live: dict[str, _LiveSubagent] = {}

    def register(self, subagent_id: str) -> None:
        task = asyncio.current_task()
        if task is None:
            raise RuntimeError("Subagent control requires an asyncio task")
        gate = asyncio.Event()
        gate.set()
        with self._lock:
            self._live[subagent_id] = _LiveSubagent(
                task=task,
                loop=asyncio.get_running_loop(),
                resume_gate=gate,
            )

    def unregister(self, subagent_id: str) -> None:
        with self._lock:
            self._live.pop(subagent_id, None)

    def cancel(self, subagent_id: str) -> bool:
        with self._lock:
            live = self._live.get(subagent_id)
        if live is None:
            return False
        live.loop.call_soon_threadsafe(live.task.cancel)
        return True

    def pause(self, subagent_id: str) -> bool:
        with self._lock:
            live = self._live.get(subagent_id)
        if live is None:
            return False
        self._dispatch(live, live.resume_gate.clear)
        return True

    def resume(self, subagent_id: str) -> bool:
        with self._lock:
            live = self._live.get(subagent_id)
        if live is None:
            return False
        self._dispatch(live, live.resume_gate.set)
        return True

    async def wait_until_resumed(self, subagent_id: str) -> bool:
        with self._lock:
            live = self._live.get(subagent_id)
        if live is None:
            return False
        await live.resume_gate.wait()
        return True

    def contains(self, subagent_id: str) -> bool:
        with self._lock:
            return subagent_id in self._live

    @staticmethod
    def _dispatch(live: _LiveSubagent, callback) -> None:
        """Apply a gate change before a durable control transition can race it."""
        try:
            same_loop = asyncio.get_running_loop() is live.loop
        except RuntimeError:
            same_loop = False
        if same_loop:
            callback()
            return
        completed: Future[None] = Future()

        def apply() -> None:
            try:
                callback()
            finally:
                completed.set_result(None)

        live.loop.call_soon_threadsafe(apply)
        completed.result(timeout=1)

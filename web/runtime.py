"""Lifecycle owners for Web graph and live run resources."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from threading import Event, Lock

from config.settings import Settings
from core.graph import AgentGraph, build_graph


@dataclass(slots=True)
class LiveRun:
    """Cancellation and task handles belonging to one active Web run."""

    cancellation_event: Event
    task: asyncio.Task[None] | None = None
    loop: asyncio.AbstractEventLoop | None = None


class RunRegistry:
    """Thread-safe registry and bounded cleanup for live Web runs."""

    def __init__(self) -> None:
        self.runs: dict[str, Event] = {}
        self._handles: dict[str, LiveRun] = {}
        self.lock = Lock()

    def register(self, run_id: str, cancellation_event: Event) -> None:
        with self.lock:
            self.runs[run_id] = cancellation_event
            self._handles[run_id] = LiveRun(cancellation_event)

    def bind_task(self, run_id: str, task: asyncio.Task[None]) -> None:
        with self.lock:
            handle = self._handles.get(run_id)
            if handle is not None:
                handle.task = task
                handle.loop = asyncio.get_running_loop()

    def cancel(self, run_id: str) -> bool:
        with self.lock:
            cancellation_event = self.runs.get(run_id)
            handle = self._handles.get(run_id)
        if cancellation_event is None:
            return False
        cancellation_event.set()
        if handle is not None and handle.task is not None and handle.loop is not None:
            handle.loop.call_soon_threadsafe(handle.task.cancel)
        return True

    def pop(self, run_id: str) -> None:
        with self.lock:
            self.runs.pop(run_id, None)
            self._handles.pop(run_id, None)

    async def cancel_all(self, timeout_seconds: float) -> None:
        with self.lock:
            handles = list(self._handles.values())
        tasks = []
        for handle in handles:
            handle.cancellation_event.set()
            if handle.task is not None:
                handle.task.cancel()
                tasks.append(handle.task)
        if tasks:
            try:
                await asyncio.wait_for(
                    asyncio.gather(*tasks, return_exceptions=True),
                    timeout=timeout_seconds,
                )
            except TimeoutError:
                pass
        with self.lock:
            self.runs.clear()
            self._handles.clear()


class RuntimeContainer:
    """Lazily builds the graph so importing the web app has no side effects."""

    def __init__(self, settings: Settings, run_registry: RunRegistry) -> None:
        self.settings = settings
        self.run_registry = run_registry
        self._runtime: AgentGraph | None = None
        self._lock = Lock()

    @property
    def runtime(self) -> AgentGraph:
        with self._lock:
            if self._runtime is None:
                self._runtime = build_graph(self.settings)
            return self._runtime

    async def reset(self) -> None:
        """Discard the graph so the next request uses updated settings."""
        with self._lock:
            runtime = self._runtime
            self._runtime = None
        if runtime is not None:
            await runtime.ashutdown()

    async def start(self) -> None:
        """Build the runtime and recover durable background work."""
        await self.runtime.astart()

    async def shutdown(self) -> bool:
        """Bound shutdown by the configured memory-worker grace period."""
        await self.run_registry.cancel_all(self.settings.run_cancel_timeout_seconds)
        with self._lock:
            if self._runtime is None:
                return True
            runtime = self._runtime
        return await runtime.ashutdown()

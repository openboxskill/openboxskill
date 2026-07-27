"""Lifecycle owners for Web graph and live run resources."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from threading import Event, Lock

from capabilities.manager import CapabilityManager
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

    def __init__(
        self,
        settings: Settings,
        run_registry: RunRegistry,
        capability_manager: CapabilityManager | None = None,
    ) -> None:
        self.settings = settings
        self.run_registry = run_registry
        self.capability_manager = capability_manager
        self._runtime: AgentGraph | None = None
        self._lock = Lock()
        self._background_tasks: set[asyncio.Task[bool]] = set()

    @property
    def runtime(self) -> AgentGraph:
        with self._lock:
            if self._runtime is None:
                self._runtime = (
                    build_graph(self.settings)
                    if self.capability_manager is None
                    else build_graph(
                        self.settings,
                        capability_manager=self.capability_manager,
                    )
                )
                self._runtime.summary_scheduler = self.schedule_summary
            return self._runtime

    def schedule_summary(self, thread_id: str) -> None:
        """Track one derived summary task under the application lifecycle."""
        runtime = self.runtime
        if not runtime.summarizer.enabled:
            return
        task = asyncio.create_task(
            runtime.summarizer.update(thread_id),
            name=f"bigbox-summary-{thread_id}",
        )
        self._background_tasks.add(task)
        task.add_done_callback(self._summary_finished)

    def _summary_finished(self, task: asyncio.Task[bool]) -> None:
        self._background_tasks.discard(task)
        if not task.cancelled():
            task.exception()

    async def _drain_background_tasks(self) -> None:
        tasks = list(self._background_tasks)
        if not tasks:
            return
        try:
            await asyncio.wait_for(
                asyncio.gather(*tasks, return_exceptions=True),
                timeout=self.settings.summary_shutdown_timeout_seconds,
            )
        except TimeoutError:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def reset(self) -> None:
        """Discard the graph so the next request uses updated settings."""
        await self._drain_background_tasks()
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
        await self._drain_background_tasks()
        with self._lock:
            if self._runtime is None:
                return True
            runtime = self._runtime
        return await runtime.ashutdown()

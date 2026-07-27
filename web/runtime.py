"""Lifecycle owners for Web graph and live run resources."""

from __future__ import annotations

from threading import Event, Lock

from config.settings import Settings
from core.graph import AgentGraph, build_graph


class RuntimeContainer:
    """Lazily builds the graph so importing the web app has no side effects."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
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
        with self._lock:
            if self._runtime is None:
                return True
            runtime = self._runtime
        return await runtime.ashutdown()


class RunRegistry:
    """Thread-safe registry of cancellation handles for live Web runs."""

    def __init__(self) -> None:
        self.runs: dict[str, Event] = {}
        self.lock = Lock()

"""Lifecycle owners for Web graph and live run resources."""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Callable
from dataclasses import dataclass
from threading import Event, Lock
from typing import Any

from capabilities.manager import CapabilityManager
from config.settings import Settings
from core.graph import AgentGraph, build_graph
from web.configuration import copy_settings_values, settings_equal


class RuntimeBusyError(RuntimeError):
    """A configuration transition was rejected while runs still hold leases."""

    def __init__(self, active_leases: int) -> None:
        self.active_leases = active_leases
        super().__init__(f"Runtime has {active_leases} active lease(s)")


class RuntimeApplyError(RuntimeError):
    """A candidate runtime failed without becoming the current generation."""

    def __init__(
        self,
        stage: str,
        *,
        error_type: str,
        rollback_failed: bool = False,
    ) -> None:
        self.stage = stage
        self.error_type = error_type
        self.rollback_failed = rollback_failed
        super().__init__(f"Runtime apply failed during {stage}: {error_type}")


@dataclass(frozen=True, slots=True)
class RuntimeLease:
    """A stable runtime generation borrowed by one active execution."""

    runtime: AgentGraph
    generation: int


@dataclass(slots=True)
class LiveRun:
    """Cancellation, task, and runtime handles belonging to one Web run."""

    cancellation_event: Event
    task: asyncio.Task[None] | None = None
    loop: asyncio.AbstractEventLoop | None = None
    runtime: AgentGraph | None = None
    generation: int | None = None


class RunRegistry:
    """Thread-safe registry and bounded cleanup for live Web runs."""

    def __init__(self) -> None:
        self.runs: dict[str, Event] = {}
        self._handles: dict[str, LiveRun] = {}
        self.lock = Lock()

    def register(
        self,
        run_id: str,
        cancellation_event: Event,
        *,
        runtime: AgentGraph | None = None,
        generation: int | None = None,
    ) -> None:
        with self.lock:
            self.runs[run_id] = cancellation_event
            self._handles[run_id] = LiveRun(
                cancellation_event,
                runtime=runtime,
                generation=generation,
            )

    def bind_task(self, run_id: str, task: asyncio.Task[None]) -> None:
        with self.lock:
            handle = self._handles.get(run_id)
            if handle is not None:
                handle.task = task
                handle.loop = asyncio.get_running_loop()

    def runtime_for(self, run_id: str) -> AgentGraph | None:
        with self.lock:
            handle = self._handles.get(run_id)
            return None if handle is None else handle.runtime

    def generation_for(self, run_id: str) -> int | None:
        with self.lock:
            handle = self._handles.get(run_id)
            return None if handle is None else handle.generation

    def active_runtimes(self) -> list[AgentGraph]:
        """Return each runtime referenced by active runs once."""
        with self.lock:
            runtimes = [handle.runtime for handle in self._handles.values()]
        unique: list[AgentGraph] = []
        seen: set[int] = set()
        for runtime in runtimes:
            if runtime is None or id(runtime) in seen:
                continue
            seen.add(id(runtime))
            unique.append(runtime)
        return unique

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
    """Own one active runtime and replace it through verified generations."""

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
        self._transition_lock = asyncio.Lock()
        self._active_leases: dict[int, int] = {}
        self._generation = 0
        self._phase = "initializing"
        self._pending_rebuild = False
        self._pending_reason: str | None = None
        self._last_transition: dict[str, Any] | None = None
        self._background_tasks: set[asyncio.Task[bool]] = set()
        self._shutting_down = False

    @property
    def generation(self) -> int:
        with self._lock:
            return self._generation

    def _build_runtime(self, settings: Settings) -> AgentGraph:
        runtime = (
            build_graph(settings)
            if self.capability_manager is None
            else build_graph(
                settings,
                capability_manager=self.capability_manager,
            )
        )
        runtime.summary_scheduler = self.schedule_summary
        return runtime

    @property
    def runtime(self) -> AgentGraph:
        with self._lock:
            if self._runtime is None:
                self._runtime = self._build_runtime(self.settings)
                if self._generation == 0:
                    self._generation = 1
            return self._runtime

    def diagnostics(self) -> dict[str, Any]:
        """Expose lifecycle state without serializing configuration values."""
        with self._lock:
            return {
                "generation": self._generation,
                "phase": self._phase,
                "active_leases": sum(self._active_leases.values()),
                "pending_rebuild": self._pending_rebuild,
                "pending_reason": self._pending_reason,
                "last_transition": (
                    None if self._last_transition is None else dict(self._last_transition)
                ),
            }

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

    async def acquire_runtime(self) -> RuntimeLease:
        """Borrow the current generation so a transition cannot close it."""
        async with self._transition_lock:
            if self._shutting_down:
                raise RuntimeError("Runtime is shutting down")
            if self._pending_rebuild and not self._active_leases:
                await self._run_pending_rebuild_locked()
            runtime = self.runtime
            generation = self.generation
            with self._lock:
                self._active_leases[generation] = (
                    self._active_leases.get(generation, 0) + 1
                )
            return RuntimeLease(runtime=runtime, generation=generation)

    async def release_runtime(self, lease: RuntimeLease) -> None:
        """Release a generation and apply a deferred rebuild when it becomes idle."""
        async with self._transition_lock:
            with self._lock:
                count = self._active_leases.get(lease.generation, 0)
                if count <= 1:
                    self._active_leases.pop(lease.generation, None)
                else:
                    self._active_leases[lease.generation] = count - 1
                should_rebuild = (
                    not self._active_leases
                    and self._pending_rebuild
                    and not self._shutting_down
                )
            if should_rebuild:
                await self._run_pending_rebuild_locked()

    async def _run_pending_rebuild_locked(self) -> None:
        reason = self._pending_reason or "deferred_reset"
        try:
            await self._replace_locked(
                self.settings.model_copy(deep=True),
                commit=None,
                reason=reason,
            )
        except RuntimeApplyError:
            # The old configuration is restored when possible. Diagnostics retain
            # the failure so a later status request can report it safely.
            pass

    async def apply_settings(
        self,
        candidate_settings: Settings,
        *,
        commit: Callable[[], Any] | None,
        reason: str,
    ) -> dict[str, Any]:
        """Validate, start, persist, and publish one candidate configuration."""
        async with self._transition_lock:
            if settings_equal(self.settings, candidate_settings):
                return {
                    "status": "skipped",
                    "reason": "unchanged",
                    "generation": self.generation,
                }
            with self._lock:
                active_leases = sum(self._active_leases.values())
            if active_leases:
                raise RuntimeBusyError(active_leases)
            return await self._replace_locked(
                candidate_settings,
                commit=commit,
                reason=reason,
            )

    async def reset(self, *, reason: str = "runtime_reset") -> dict[str, Any]:
        """Rebuild now when idle, or defer until the final lease is released."""
        async with self._transition_lock:
            with self._lock:
                active_leases = sum(self._active_leases.values())
                if active_leases:
                    self._pending_rebuild = True
                    self._pending_reason = reason
                    self._phase = "deferred"
                    self._last_transition = {
                        "status": "deferred",
                        "reason": reason,
                        "generation": self._generation,
                    }
                    return {
                        "status": "deferred",
                        "reason": reason,
                        "generation": self._generation,
                        "active_leases": active_leases,
                    }
            return await self._replace_locked(
                self.settings.model_copy(deep=True),
                commit=None,
                reason=reason,
            )

    async def _replace_locked(
        self,
        candidate_settings: Settings,
        *,
        commit: Callable[[], Any] | None,
        reason: str,
    ) -> dict[str, Any]:
        previous_settings = self.settings.model_copy(deep=True)
        previous_generation = self.generation
        with self._lock:
            previous_runtime = self._runtime
            self._phase = "switching"
            self._pending_rebuild = False
            self._pending_reason = None

        await self._drain_background_tasks()
        if previous_runtime is not None:
            try:
                await previous_runtime.ashutdown()
            except Exception as exc:
                with self._lock:
                    self._phase = "error"
                    self._last_transition = {
                        "status": "failed",
                        "reason": reason,
                        "failed_stage": "shutdown",
                        "error_type": type(exc).__name__,
                        "generation": previous_generation,
                    }
                raise RuntimeApplyError(
                    "shutdown",
                    error_type=type(exc).__name__,
                ) from exc

        try:
            candidate_runtime = self._build_runtime(candidate_settings)
        except Exception as exc:
            await self._restore_previous_locked(
                previous_settings,
                previous_generation=previous_generation,
                reason=reason,
                failed_stage="build",
                error_type=type(exc).__name__,
            )
            raise RuntimeApplyError("build", error_type=type(exc).__name__) from exc

        try:
            await candidate_runtime.astart()
        except Exception as exc:
            await _safe_shutdown(candidate_runtime)
            await self._restore_previous_locked(
                previous_settings,
                previous_generation=previous_generation,
                reason=reason,
                failed_stage="start",
                error_type=type(exc).__name__,
            )
            raise RuntimeApplyError("start", error_type=type(exc).__name__) from exc

        try:
            if commit is not None:
                result = commit()
                if inspect.isawaitable(result):
                    await result
            copy_settings_values(self.settings, candidate_settings)
        except Exception as exc:
            await _safe_shutdown(candidate_runtime)
            await self._restore_previous_locked(
                previous_settings,
                previous_generation=previous_generation,
                reason=reason,
                failed_stage="commit",
                error_type=type(exc).__name__,
            )
            raise RuntimeApplyError("commit", error_type=type(exc).__name__) from exc

        next_generation = max(1, previous_generation + 1)
        with self._lock:
            self._runtime = candidate_runtime
            self._generation = next_generation
            self._phase = "ready"
            self._last_transition = {
                "status": "applied",
                "reason": reason,
                "previous_generation": previous_generation,
                "generation": next_generation,
            }
        return dict(self._last_transition)

    async def _restore_previous_locked(
        self,
        previous_settings: Settings,
        *,
        previous_generation: int,
        reason: str,
        failed_stage: str,
        error_type: str,
    ) -> None:
        copy_settings_values(self.settings, previous_settings)
        try:
            restored_runtime = self._build_runtime(previous_settings)
            await restored_runtime.astart()
        except Exception as rollback_exc:
            with self._lock:
                self._runtime = None
                self._phase = "error"
                self._last_transition = {
                    "status": "rollback_failed",
                    "reason": reason,
                    "failed_stage": failed_stage,
                    "error_type": error_type,
                    "rollback_error_type": type(rollback_exc).__name__,
                    "generation": previous_generation,
                }
            raise RuntimeApplyError(
                "rollback",
                error_type=type(rollback_exc).__name__,
                rollback_failed=True,
            ) from rollback_exc

        with self._lock:
            self._runtime = restored_runtime
        self._record_rollback(
            reason=reason,
            generation=previous_generation,
            failed_stage=failed_stage,
            error_type=error_type,
        )

    def _record_rollback(
        self,
        *,
        reason: str,
        generation: int,
        failed_stage: str,
        error_type: str,
    ) -> None:
        with self._lock:
            self._phase = "ready"
            self._last_transition = {
                "status": "rolled_back",
                "reason": reason,
                "failed_stage": failed_stage,
                "error_type": error_type,
                "generation": generation,
            }

    async def start(self) -> None:
        """Build the initial generation and recover durable background work."""
        async with self._transition_lock:
            runtime = self.runtime
            await runtime.astart()
            with self._lock:
                self._phase = "ready"
                self._last_transition = {
                    "status": "started",
                    "reason": "application_start",
                    "generation": self._generation,
                }

    async def shutdown(self) -> bool:
        """Bound shutdown by the configured memory-worker grace period."""
        self._shutting_down = True
        await self.run_registry.cancel_all(self.settings.run_cancel_timeout_seconds)
        async with self._transition_lock:
            await self._drain_background_tasks()
            with self._lock:
                if self._runtime is None:
                    self._phase = "stopped"
                    return True
                runtime = self._runtime
            closed = await runtime.ashutdown()
            with self._lock:
                self._phase = "stopped"
            return closed


async def _safe_shutdown(runtime: AgentGraph) -> None:
    try:
        await runtime.ashutdown()
    except Exception:  # noqa: BLE001 - cleanup must not replace the primary apply error
        return

"""Lifecycle owners for Web graph and live run resources."""

from __future__ import annotations

import asyncio
import inspect
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from threading import Event, Lock
from typing import Any

from capabilities.manager import CapabilityManager
from config.settings import Settings
from context.message_queue import MessageQueue
from core.automation_wake import WindowsAutomationWake, earliest_wake_at
from core.automations import AutomationScheduler, AutomationStore, AutomationThreadBusy
from core.goal_continuation import GoalContinuationWorker
from core.graph import AgentGraph, build_graph
from core.project_guidance import ProjectGuidanceLoader
from core.project_profiles import ProjectProfileStore
from core.safety.approval import ApprovalBroker
from core.worktrees import WorktreeManager
from web.configuration import copy_settings_values, settings_equal

logger = logging.getLogger(__name__)

QueuedMessageHandler = Callable[..., Awaitable[dict[str, Any]]]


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
    purpose: str = "execution"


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

    def contains(self, run_id: str) -> bool:
        """Return whether a public run ID is currently registered."""
        with self.lock:
            return run_id in self._handles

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
        message_queue: MessageQueue | None = None,
        project_profiles: ProjectProfileStore | None = None,
        guidance_loader: ProjectGuidanceLoader | None = None,
        automation_wake: WindowsAutomationWake | None = None,
    ) -> None:
        self.settings = settings
        self.run_registry = run_registry
        self.capability_manager = capability_manager
        self.message_queue = message_queue
        self.project_profiles = project_profiles
        self.guidance_loader = guidance_loader
        self.automation_wake = automation_wake
        self._runtime: AgentGraph | None = None
        self._lock = Lock()
        self._transition_lock = asyncio.Lock()
        self._active_leases: dict[int, int] = {}
        self._active_execution_leases: dict[int, int] = {}
        self._generation = 0
        self._phase = "initializing"
        self._pending_rebuild = False
        self._pending_reason: str | None = None
        self._last_transition: dict[str, Any] | None = None
        self._background_tasks: set[asyncio.Task[bool]] = set()
        self._shutting_down = False
        self._queued_message_handler: QueuedMessageHandler | None = None
        self.automation_store = AutomationStore(
            settings.bigbox_memory_dir / "automations.sqlite"
        )
        self.automation_scheduler = AutomationScheduler(
            self.automation_store,
            self._execute_automation,
            archive=self._archive_automation_session,
            schedule_changed=(self.reconcile_wake if automation_wake else None),
        )
        self.goal_continuation_worker = GoalContinuationWorker(
            lambda: self.runtime.goal_store,
            self._execute_goal_continuation,
            poll_seconds=settings.goal_continuation_poll_seconds,
            lease_seconds=settings.goal_continuation_lease_seconds,
            failure_delay_seconds=settings.goal_continuation_busy_delay_seconds,
        )
        permission_roots = (
            capability_manager.snapshot()["permissions"]["roots"]
            if capability_manager is not None
            else []
        )
        self.worktree_manager = WorktreeManager(
            settings.resolved_managed_worktree_root,
            settings.bigbox_memory_dir / "worktrees.sqlite",
            allowed_project_roots=[settings.resolved_agent_workspace, *permission_roots],
        )

    def set_queued_message_handler(self, handler: QueuedMessageHandler) -> None:
        """Install the normal chat executor used when any run releases a task."""
        self._queued_message_handler = handler

    async def drain_message_queue(self, thread_id: str) -> None:
        """Serially execute queued user messages, preserving ownership until empty."""
        if self.message_queue is None:
            return
        queued_message = self.message_queue.finish_run(thread_id)
        while queued_message is not None:
            handler = self._queued_message_handler
            if handler is None:
                # App assembly installs the handler before startup. Keep the message
                # recoverable if an isolated RuntimeContainer omitted that wiring.
                self.message_queue.restore_and_release(thread_id, queued_message)
                return
            try:
                await handler(
                    thread_id=thread_id,
                    message=str(queued_message.get("message", "")),
                    attachment_ids=[
                        str(item) for item in queued_message.get("attachments") or []
                    ],
                    queued_at=str(queued_message["queued_at"]),
                )
            except Exception:
                logger.exception("Queued chat processing failed for thread %s", thread_id)
            queued_message = self.message_queue.finish_run(thread_id)

    async def _execute_goal_continuation(self, goal: dict[str, Any]) -> None:
        """Run one claimed Goal round through the same task and graph."""
        thread_id = str(goal["thread_id"])
        run_id = str(goal["continuation_run_id"])
        if self.message_queue is not None and not self.message_queue.begin_run_if_idle(
            thread_id
        ):
            self.runtime.goal_store.defer_continuation(
                str(goal["goal_id"]),
                run_id,
                delay_seconds=self.settings.goal_continuation_busy_delay_seconds,
                reason="thread_busy",
            )
            return

        lease: RuntimeLease | None = None
        cancellation_event = Event()
        registered = False
        try:
            lease = await self.acquire_runtime()
            current = lease.runtime.goal_store.unfinished(thread_id)
            if (
                current is None
                or current["goal_id"] != goal["goal_id"]
                or current["status"] != "active"
                or current.get("continuation_run_id") != run_id
            ):
                return
            session = lease.runtime.context_engine.sessions.load(thread_id)
            project_context = dict(session.get("state", {}).get("project_context") or {})
            project_default = (
                self.project_profiles.configured_mode_for_context(project_context)
                if self.project_profiles is not None
                else None
            )
            project_path = project_context.get("source_project_path") or project_context.get(
                "project_path"
            )
            session = lease.runtime.context_engine.sessions.resolve_collaboration_mode(
                thread_id,
                project_default=project_default,
                project_path=project_path,
            )
            collaboration_mode = session["metadata"]["collaboration_mode"]
            task_permissions = session["metadata"].get("task_permissions")
            prompt = f"继续推进长期目标：{current['objective']}"
            incoming_message = {
                "id": f"{run_id}:goal",
                "role": "user",
                "content": prompt,
                "goal_continuation": True,
                "goal_id": current["goal_id"],
                "continuation_round": current["continuation_round"],
            }
            self.run_registry.register(
                run_id,
                cancellation_event,
                runtime=lease.runtime,
                generation=lease.generation,
            )
            task = asyncio.current_task()
            if task is not None:
                self.run_registry.bind_task(run_id, task)
            registered = True
            await lease.runtime.ainvoke(
                prompt,
                thread_id=thread_id,
                incoming_messages=[incoming_message],
                project_context=project_context,
                run_id=run_id,
                cancellation_event=cancellation_event,
                approval_broker=ApprovalBroker(
                    timeout_seconds=self.settings.approval_timeout_seconds,
                    mode="auto_deny",
                ),
                collaboration_mode=collaboration_mode,
                task_permissions=task_permissions,
            )
        finally:
            if registered:
                self.run_registry.pop(run_id)
            if lease is not None:
                await self.release_runtime(lease)
            if self.message_queue is not None:
                await self.drain_message_queue(thread_id)

    async def _execute_automation(
        self,
        automation: dict[str, Any],
        execution_id: str,
    ) -> dict[str, Any]:
        """Wake the normal graph path without granting interactive approvals."""
        thread_id = str(automation["thread_id"])
        if self.message_queue is not None and not self.message_queue.begin_run_if_idle(
            thread_id
        ):
            raise AutomationThreadBusy("thread_busy")
        lease: RuntimeLease | None = None
        cancellation_event = Event()
        registered = False
        try:
            lease = await self.acquire_runtime()
            self.run_registry.register(
                execution_id,
                cancellation_event,
                runtime=lease.runtime,
                generation=lease.generation,
            )
            task = asyncio.current_task()
            if task is not None:
                self.run_registry.bind_task(execution_id, task)
            registered = True
            project_context = dict(automation.get("project_context") or {})
            worktree = None
            if automation.get("run_in_worktree"):
                project_path = project_context.get("project_path")
                if not project_path:
                    raise ValueError("Worktree automation requires a selected Git project")
                worktree = await asyncio.to_thread(
                    self.worktree_manager.create,
                    owner_type="automation",
                    owner_id=automation["automation_id"],
                    execution_id=execution_id,
                    project_path=project_path,
                )
                project_context = {
                    **project_context,
                    "project_name": Path(worktree["worktree_path"]).name,
                    "project_path": worktree["worktree_path"],
                    "relative_path": ".",
                    "worktree_id": worktree["worktree_id"],
                    "source_project_path": project_path,
                }
            incoming_message = {
                "id": f"{execution_id}:user",
                "role": "user",
                "content": automation["prompt"],
                "automation_id": automation["automation_id"],
                "automation_execution_id": execution_id,
            }
            project_default = (
                self.project_profiles.configured_mode_for_context(project_context)
                if self.project_profiles is not None
                else None
            )
            project_path = project_context.get("source_project_path") or project_context.get(
                "project_path"
            )
            session_state = lease.runtime.context_engine.sessions.resolve_collaboration_mode(
                automation["thread_id"],
                project_default=project_default,
                project_path=project_path,
            )
            collaboration_mode = session_state["metadata"]["collaboration_mode"]
            task_permissions = session_state["metadata"].get("task_permissions")
            state = await lease.runtime.ainvoke(
                automation["prompt"],
                thread_id=automation["thread_id"],
                incoming_messages=[incoming_message],
                project_context=project_context,
                run_id=execution_id,
                cancellation_event=cancellation_event,
                approval_broker=ApprovalBroker(
                    timeout_seconds=self.settings.approval_timeout_seconds,
                    mode="auto_deny",
                ),
                collaboration_mode=collaboration_mode,
                task_permissions=task_permissions,
            )
            if worktree is not None:
                state["final_result"]["worktree"] = worktree
            return {"output": state["final_result"]}
        finally:
            if registered:
                self.run_registry.pop(execution_id)
            if lease is not None:
                await self.release_runtime(lease)
            if self.message_queue is not None:
                await self.drain_message_queue(thread_id)

    async def _archive_automation_session(self, receipt: dict[str, Any]) -> bool:
        """Apply one durable post-success archive receipt at an idle task boundary."""
        thread_id = str(receipt["thread_id"])
        if self.message_queue is None:
            raise AutomationThreadBusy("message_queue_unavailable")
        runtime = self.runtime
        sessions = runtime.context_engine.sessions
        if not self.message_queue.begin_mutation_if_idle(thread_id):
            raise AutomationThreadBusy("thread_busy")
        try:
            updated = sessions.update_metadata(thread_id, archived=True)
            if updated is None:
                return False
            project_context = updated.get("state", {}).get("project_context") or {}
            hook_cwd = Path(
                project_context.get("project_path") or runtime.permission_workspace
            ).resolve()
            await runtime.hook_manager.finish_session(
                thread_id,
                cwd=hook_cwd,
                reason="automation_completed",
            )
            return True
        finally:
            self.message_queue.end_mutation(thread_id)

    @property
    def generation(self) -> int:
        with self._lock:
            return self._generation

    def _build_runtime(self, settings: Settings) -> AgentGraph:
        options: dict[str, Any] = {}
        if self.capability_manager is not None:
            options["capability_manager"] = self.capability_manager
        if self.guidance_loader is not None:
            options["guidance_loader"] = self.guidance_loader
        runtime = build_graph(settings, **options)
        runtime.summary_scheduler = self.schedule_summary
        context_engine = getattr(runtime, "context_engine", None)
        if context_engine is not None:
            context_engine.message_queue = self.message_queue
        goal_store = getattr(runtime, "goal_store", None)
        if goal_store is not None:
            goal_store.set_schedule_observer(self.reconcile_wake)
        return runtime

    def earliest_wake_at(self) -> datetime | None:
        """Earliest durable wake across Automations and Goal continuations."""
        candidates = [self.automation_store.next_wake_at()]
        with self._lock:
            runtime = self._runtime
        goal_store = getattr(runtime, "goal_store", None) if runtime else None
        if goal_store is not None:
            candidates.append(goal_store.next_continuation_at())
        return earliest_wake_at(*candidates)

    def reconcile_wake(self, _automation_next: datetime | None = None) -> None:
        """Best-effort OS wake refresh; failures stay diagnostic-only."""
        if self.automation_wake is None:
            return
        try:
            self.automation_wake.reconcile(self.earliest_wake_at())
        except Exception:  # wake refresh must not rewrite state
            logger.warning("Automation OS wake refresh failed", exc_info=True)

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
                "active_execution_leases": sum(
                    self._active_execution_leases.values()
                ),
                "active_request_leases": (
                    sum(self._active_leases.values())
                    - sum(self._active_execution_leases.values())
                ),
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
        updater = (
            self._update_summary_with_hooks(runtime, thread_id)
            if all(
                hasattr(runtime, name)
                for name in ("context_engine", "hook_manager", "permission_workspace")
            )
            else runtime.summarizer.update(thread_id)
        )
        task = asyncio.create_task(
            updater,
            name=f"bigbox-summary-{thread_id}",
        )
        self._background_tasks.add(task)
        task.add_done_callback(self._summary_finished)

    async def _update_summary_with_hooks(
        self,
        runtime: AgentGraph,
        thread_id: str,
    ) -> bool:
        saved = await asyncio.to_thread(runtime.context_engine.sessions.load, thread_id)
        project = saved.get("state", {}).get("project_context") or {}
        cwd = Path(project.get("project_path") or runtime.permission_workspace).resolve()
        common = {
            "session_id": thread_id,
            "transcript_path": None,
            "cwd": str(cwd),
            "trigger": "auto",
            "custom_instructions": None,
        }
        await runtime.hook_manager.run(
            "PreCompact",
            {**common, "hook_event_name": "PreCompact"},
            cwd=cwd,
            matcher_value="auto",
            session_id=thread_id,
        )
        updated = await runtime.summarizer.update(thread_id)
        if updated:
            await runtime.hook_manager.run(
                "PostCompact",
                {**common, "hook_event_name": "PostCompact"},
                cwd=cwd,
                matcher_value="auto",
                session_id=thread_id,
            )
        return updated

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

    async def acquire_runtime(self, *, purpose: str = "execution") -> RuntimeLease:
        """Borrow the current generation so a transition cannot close it."""
        if purpose not in {"execution", "request"}:
            raise ValueError("Runtime lease purpose must be execution or request")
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
                if purpose == "execution":
                    self._active_execution_leases[generation] = (
                        self._active_execution_leases.get(generation, 0) + 1
                    )
            return RuntimeLease(runtime=runtime, generation=generation, purpose=purpose)

    async def release_runtime(self, lease: RuntimeLease) -> None:
        """Release a generation and apply a deferred rebuild when it becomes idle."""
        async with self._transition_lock:
            with self._lock:
                count = self._active_leases.get(lease.generation, 0)
                if count <= 1:
                    self._active_leases.pop(lease.generation, None)
                else:
                    self._active_leases[lease.generation] = count - 1
                if lease.purpose == "execution":
                    execution_count = self._active_execution_leases.get(
                        lease.generation, 0
                    )
                    if execution_count <= 1:
                        self._active_execution_leases.pop(lease.generation, None)
                    else:
                        self._active_execution_leases[lease.generation] = (
                            execution_count - 1
                        )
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
        self.goal_continuation_worker.configure(
            poll_seconds=self.settings.goal_continuation_poll_seconds,
            lease_seconds=self.settings.goal_continuation_lease_seconds,
            failure_delay_seconds=self.settings.goal_continuation_busy_delay_seconds,
        )
        if self.settings.goal_continuation_enabled:
            self.goal_continuation_worker.start()
        else:
            await self.goal_continuation_worker.stop()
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

    async def start(self, *, background_workers: bool = True) -> None:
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
            if background_workers:
                self.automation_scheduler.start()
            if background_workers and self.settings.goal_continuation_enabled:
                self.goal_continuation_worker.start()

    async def shutdown(self) -> bool:
        """Bound shutdown by the configured memory-worker grace period."""
        self._shutting_down = True
        await self.goal_continuation_worker.stop()
        await self.automation_scheduler.stop()
        for runtime in [self.runtime, *self.run_registry.active_runtimes()]:
            runtime.approval_broker.shutdown()
        await self.run_registry.cancel_all(self.settings.run_cancel_timeout_seconds)
        async with self._transition_lock:
            await self._drain_background_tasks()
            with self._lock:
                if self._runtime is None:
                    self._phase = "stopped"
                    self.worktree_manager.close()
                    self.automation_store.close()
                    return True
                runtime = self._runtime
            closed = await runtime.ashutdown()
            self.worktree_manager.close()
            with self._lock:
                self._phase = "stopped"
            self.automation_store.close()
            return closed


async def _safe_shutdown(runtime: AgentGraph) -> None:
    try:
        await runtime.ashutdown()
    except Exception:  # noqa: BLE001 - cleanup must not replace the primary apply error
        return

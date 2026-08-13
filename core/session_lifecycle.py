"""Cross-store task Session lifecycle operations."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from core.session_handoff import (
    build_handoff_bundle,
    destination_thread_id,
    verify_handoff_bundle,
)


class SessionForkBusy(RuntimeError):
    """The source or destination task identity is already owned or queued."""


class SessionForkRecoverable(RuntimeError):
    """The source has execution state that cannot be safely copied."""


class SessionHandoffBusy(RuntimeError):
    """The source or deterministic destination is active or queued."""


class SessionHandoffRecoverable(RuntimeError):
    """The source has a checkpoint that is intentionally not transferable."""


class SessionDeleteNotFound(RuntimeError):
    """The task does not exist or is already a tombstone."""


class SessionDeleteNotArchived(RuntimeError):
    """The task must be archived before destructive erasure."""


class SessionDeleteBusy(RuntimeError):
    """The task is active or has queued user input."""


class SessionDeleteRecoverable(RuntimeError):
    """The task has a recoverable checkpointed execution."""


class SessionDeleteLinkedAutomations(RuntimeError):
    """Scheduled tasks still target this task identity."""


class SessionDeleteLinkedWorktrees(RuntimeError):
    """A managed task worktree still belongs to this task."""


async def fork_session_snapshot(
    *,
    container: Any,
    message_queue: Any,
    source_thread_id: str,
    destination_thread_id: str,
    title: str | None,
    runtime: Any | None = None,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Fork one idle task at a stable boundary across Session and Goal stores."""
    lease = None
    if runtime is None:
        lease = await container.acquire_runtime(purpose="request")
        runtime = lease.runtime
    claimed: list[str] = []
    try:
        # Stable ordering prevents simultaneous A->B and B->A operations from
        # each retaining one identity while waiting for the other.
        for thread_id in sorted({source_thread_id, destination_thread_id}):
            if message_queue.size(thread_id) > 0 or not (
                message_queue.begin_run_if_idle(thread_id)
            ):
                raise SessionForkBusy(thread_id)
            claimed.append(thread_id)
        if await runtime.checkpoints.conversation_has_open_run(source_thread_id):
            raise SessionForkRecoverable(source_thread_id)
        forked = runtime.context_engine.sessions.fork(
            source_thread_id,
            destination_thread_id,
            title=title,
        )
        if forked is None:
            return None, None
        goal = runtime.goal_store.fork(source_thread_id, destination_thread_id)
        return forked, goal
    finally:
        try:
            for thread_id in reversed(claimed):
                await container.drain_message_queue(thread_id)
        finally:
            if lease is not None:
                await container.release_runtime(lease)


async def export_session_handoff(
    *,
    container: Any,
    message_queue: Any,
    project_catalog: Any,
    source_thread_id: str,
    runtime: Any | None = None,
) -> dict[str, Any] | None:
    """Export one idle Session at a stable content boundary."""
    lease = None
    if runtime is None:
        lease = await container.acquire_runtime(purpose="request")
        runtime = lease.runtime
    claimed = False
    try:
        if message_queue.size(source_thread_id) > 0 or not message_queue.begin_run_if_idle(
            source_thread_id
        ):
            raise SessionHandoffBusy(source_thread_id)
        claimed = True
        if await runtime.checkpoints.conversation_has_open_run(source_thread_id):
            raise SessionHandoffRecoverable(source_thread_id)
        sessions = runtime.context_engine.sessions
        saved = sessions.load(source_thread_id)
        if saved.get("updated_at") is None or saved.get("metadata", {}).get("deleted"):
            return None
        project_context = project_catalog.normalize_context(
            saved.get("state", {}).get("project_context") or {}
        )
        identity_store = project_catalog.identity_store
        if identity_store is None:
            raise ValueError("Project identities are unavailable")
        return build_handoff_bundle(
            saved,
            source_host_id=identity_store.host_id(),
            project_context=project_context,
        )
    finally:
        try:
            if claimed:
                await container.drain_message_queue(source_thread_id)
        finally:
            if lease is not None:
                await container.release_runtime(lease)


async def import_session_handoff(
    *,
    container: Any,
    message_queue: Any,
    project_catalog: Any,
    bundle: dict[str, Any],
    runtime: Any | None = None,
) -> tuple[dict[str, Any], bool]:
    """Import a verified bundle as one retry-safe, Plan-mode local task."""
    verified = verify_handoff_bundle(bundle)
    project = verified["project"]
    project_context = project_catalog.normalize_context(
        {
            "project_id": project["project_id"],
            "project_host_id": project["host_id"],
            "portable_key": project["portable_key"],
            "relative_path": project["relative_path"],
            "selected_files": project["selected_files"],
        }
    )
    thread_id = destination_thread_id(verified)
    lease = None
    if runtime is None:
        lease = await container.acquire_runtime(purpose="request")
        runtime = lease.runtime
    claimed = False
    try:
        if message_queue.size(thread_id) > 0 or not message_queue.begin_run_if_idle(thread_id):
            raise SessionHandoffBusy(thread_id)
        claimed = True
        return runtime.context_engine.sessions.import_handoff(
            thread_id,
            bundle=verified,
            project_context=project_context,
        )
    finally:
        try:
            if claimed:
                await container.drain_message_queue(thread_id)
        finally:
            if lease is not None:
                await container.release_runtime(lease)


async def delete_session_permanently(
    *,
    container: Any,
    message_queue: Any,
    thread_id: str,
    runtime: Any | None = None,
) -> None:
    """Erase one archived task while its runtime generation and identity are reserved."""
    lease = None
    if runtime is None:
        lease = await container.acquire_runtime(purpose="request")
        runtime = lease.runtime
    claimed = False
    try:
        sessions = runtime.context_engine.sessions
        saved = sessions.load(thread_id)
        if saved.get("updated_at") is None or saved.get("metadata", {}).get("deleted"):
            raise SessionDeleteNotFound(thread_id)
        if not saved.get("metadata", {}).get("archived"):
            raise SessionDeleteNotArchived(thread_id)
        if message_queue.size(thread_id) > 0 or not message_queue.begin_run_if_idle(thread_id):
            raise SessionDeleteBusy(thread_id)
        claimed = True
        if await runtime.checkpoints.conversation_has_open_run(thread_id):
            raise SessionDeleteRecoverable(thread_id)
        if container.automation_store.for_thread(thread_id):
            raise SessionDeleteLinkedAutomations(thread_id)
        linked_worktrees = [
            item
            for item in container.worktree_manager.list(owner_id=thread_id)
            if item.get("owner_type") == "task" and item.get("status") != "removed"
        ]
        if linked_worktrees:
            raise SessionDeleteLinkedWorktrees(thread_id)
        project_context = saved.get("state", {}).get("project_context") or {}
        hook_cwd = Path(
            project_context.get("project_path") or runtime.permission_workspace
        ).resolve()
        await runtime.hook_manager.finish_session(
            thread_id,
            cwd=hook_cwd,
            reason="deleted",
        )
        await runtime.checkpoints.erase_conversation(thread_id)
        runtime.subagent_store.erase_thread(thread_id)
        runtime.goal_store.erase_thread(thread_id)
        if not sessions.delete(thread_id):
            raise SessionDeleteNotFound(thread_id)
    finally:
        try:
            if claimed:
                await container.drain_message_queue(thread_id)
        finally:
            if lease is not None:
                await container.release_runtime(lease)

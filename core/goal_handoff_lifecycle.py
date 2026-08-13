"""Stable source/target boundaries for cross-host Goal handoff."""

from __future__ import annotations

from typing import Any

from core.goal_handoff import (
    build_goal_handoff_bundle,
    verify_goal_handoff_bundle,
)
from core.goals import GoalTransitionError
from core.session_handoff import (
    build_handoff_bundle,
    destination_thread_id,
)


class GoalHandoffBusy(RuntimeError):
    """The source or target task is active or has queued input."""


async def export_goal_handoff(
    *,
    container: Any,
    message_queue: Any,
    project_catalog: Any,
    source_thread_id: str,
    runtime: Any | None = None,
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """Prepare an exact export and pause active source continuation ownership."""
    lease = None
    if runtime is None:
        lease = await container.acquire_runtime(purpose="request")
        runtime = lease.runtime
    claimed = False
    try:
        if message_queue.size(source_thread_id) > 0 or not message_queue.begin_run_if_idle(
            source_thread_id
        ):
            raise GoalHandoffBusy(source_thread_id)
        claimed = True
        saved = runtime.context_engine.sessions.load(source_thread_id)
        goal = runtime.goal_store.unfinished(source_thread_id)
        if saved.get("updated_at") is None or saved.get("metadata", {}).get("deleted") or goal is None:
            return None
        project_context = project_catalog.normalize_context(
            saved.get("state", {}).get("project_context") or {}
        )
        identity_store = project_catalog.identity_store
        if identity_store is None:
            raise ValueError("Project identities are unavailable")
        session_bundle = build_handoff_bundle(
            saved,
            source_host_id=identity_store.host_id(),
            project_context=project_context,
        )
        prior = runtime.goal_store.latest_handoff_export(
            source_thread_id,
            goal_revision=int(goal["revision"]),
            session_source_revision=session_bundle["source_revision"],
        )
        if prior is not None:
            return verify_goal_handoff_bundle(prior), goal
        boundary = await runtime.checkpoints.latest_open_run(source_thread_id)
        bundle = build_goal_handoff_bundle(
            session_bundle=session_bundle,
            goal=goal,
            recent_evidence=runtime.goal_store.recent_evidence(source_thread_id),
            recoverable_boundary=boundary,
        )
        source_goal, prepared = runtime.goal_store.prepare_handoff_export(
            source_thread_id,
            bundle=bundle,
            expected_goal_revision=int(goal["revision"]),
            session_source_revision=session_bundle["source_revision"],
        )
        return prepared, source_goal
    finally:
        try:
            if claimed:
                await container.drain_message_queue(source_thread_id)
        finally:
            if lease is not None:
                await container.release_runtime(lease)


async def import_goal_handoff(
    *,
    container: Any,
    message_queue: Any,
    project_catalog: Any,
    bundle: dict[str, Any],
    runtime: Any | None = None,
) -> tuple[dict[str, Any], dict[str, Any], bool, bool]:
    """Import Session + paused Goal with a durable cross-store recovery stage."""
    verified = verify_goal_handoff_bundle(bundle)
    session_bundle = verified["session_bundle"]
    project = session_bundle["project"]
    project_context = project_catalog.normalize_context(
        {
            "project_id": project["project_id"],
            "project_host_id": project["host_id"],
            "portable_key": project["portable_key"],
            "relative_path": project["relative_path"],
            "selected_files": project["selected_files"],
        }
    )
    thread_id = destination_thread_id(session_bundle)
    lease = None
    if runtime is None:
        lease = await container.acquire_runtime(purpose="request")
        runtime = lease.runtime
    claimed = False
    try:
        if message_queue.size(thread_id) > 0 or not message_queue.begin_run_if_idle(thread_id):
            raise GoalHandoffBusy(thread_id)
        claimed = True
        sessions = runtime.context_engine.sessions
        imported, session_created = sessions.import_handoff(
            thread_id,
            bundle=session_bundle,
            project_context=project_context,
            goal_handoff=verified,
        )
        imported = sessions.stage_goal_handoff(
            thread_id,
            session_transfer_id=session_bundle["transfer_id"],
            goal_bundle=verified,
        )
        try:
            goal, goal_created = runtime.goal_store.import_handoff(
                thread_id,
                bundle=verified,
            )
        except GoalTransitionError:
            sessions.finish_goal_handoff(
                thread_id,
                transfer_id=verified["transfer_id"],
                status="conflict",
            )
            raise
        imported = sessions.finish_goal_handoff(
            thread_id,
            transfer_id=verified["transfer_id"],
        )
        return imported, goal, session_created, goal_created
    finally:
        try:
            if claimed:
                await container.drain_message_queue(thread_id)
        finally:
            if lease is not None:
                await container.release_runtime(lease)


def recover_goal_handoff_imports(runtime: Any) -> dict[str, int]:
    """Materialize or mark every Session-staged Goal import during startup."""
    sessions = runtime.context_engine.sessions
    recovered = conflicts = invalid = 0
    for thread_id, raw in sessions.pending_goal_handoffs():
        try:
            bundle = verify_goal_handoff_bundle(raw)
            expected_thread = destination_thread_id(bundle["session_bundle"])
            if expected_thread != thread_id:
                raise ValueError("Goal handoff destination identity changed")
            runtime.goal_store.import_handoff(thread_id, bundle=bundle)
            sessions.finish_goal_handoff(
                thread_id,
                transfer_id=bundle["transfer_id"],
            )
            recovered += 1
        except GoalTransitionError:
            sessions.finish_goal_handoff(
                thread_id,
                transfer_id=str(raw.get("transfer_id") or ""),
                status="conflict",
            )
            conflicts += 1
        except (KeyError, TypeError, ValueError):
            transfer_id = str(raw.get("transfer_id") or "")
            if transfer_id:
                try:
                    sessions.finish_goal_handoff(
                        thread_id,
                        transfer_id=transfer_id,
                        status="conflict",
                    )
                except ValueError:
                    pass
            invalid += 1
    return {"recovered": recovered, "conflicts": conflicts, "invalid": invalid}

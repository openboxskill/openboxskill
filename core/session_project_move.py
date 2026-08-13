"""Safe cross-store project rebinding for one authoritative task Session."""

from __future__ import annotations

from typing import Any

from context.session_store import SessionProjectMoveConflict


class SessionProjectMoveBusy(RuntimeError):
    """The task is active, queued, or already changing lifecycle metadata."""


class SessionProjectMoveRecoverable(RuntimeError):
    """The task owns a recoverable checkpointed execution."""


class SessionProjectMoveLinkedGoal(RuntimeError):
    """An unfinished Goal still belongs to the task's current project."""


class SessionProjectMoveLinkedAutomations(RuntimeError):
    """One or more Automations still target the task."""


class SessionProjectMoveLinkedWorktrees(RuntimeError):
    """One or more managed worktrees still belong to the task."""


class SessionProjectMoveUnsafeWorktrees(RuntimeError):
    """A linked worktree is dirty, missing, errored, or otherwise unsafe to clean."""


class SessionProjectMoveLinkedObjectBusy(RuntimeError):
    """A Goal continuation or Automation execution currently owns a linked object."""


def _project_id(context: dict[str, Any]) -> str | None:
    return str(context.get("project_id") or "") or None


def _linked_snapshot(container: Any, runtime: Any, thread_id: str) -> dict[str, Any]:
    goal = runtime.goal_store.unfinished(thread_id)
    automations = container.automation_store.for_thread(thread_id)
    worktrees = [
        item
        for item in container.worktree_manager.list(owner_id=thread_id)
        if item.get("owner_type") == "task" and item.get("status") != "removed"
    ]
    return {"goal": goal, "automations": automations, "worktrees": worktrees}


def _public_preflight(linked: dict[str, Any]) -> dict[str, Any]:
    goal = linked["goal"]
    automations = linked["automations"]
    worktrees = linked["worktrees"]
    return {
        "goal": None
        if goal is None
        else {
            "goal_id": goal["goal_id"],
            "objective": goal["objective"],
            "status": goal["status"],
            "can_semantic_restart": not (
                goal.get("continuation_status") == "running"
                or goal.get("continuation_run_id")
            ),
        },
        "automations": [
            {
                "automation_id": item["automation_id"],
                "name": item["name"],
                "status": item["status"],
                "can_retarget": not (
                    item.get("pending_execution_id") and item.get("next_run_at") is None
                ),
            }
            for item in automations
        ],
        "worktrees": [
            {
                "worktree_id": item["worktree_id"],
                "branch": item["branch"],
                "status": item["status"],
                "dirty": bool(item.get("dirty")),
                "can_remove_preserving_branch": (
                    item.get("status") == "active" and not item.get("dirty")
                ),
            }
            for item in worktrees
        ],
        "required_options": {
            "semantic_restart_goal": goal is not None,
            "retarget_automations": bool(automations),
            "remove_clean_worktrees": bool(worktrees),
        },
        "has_unsafe_blockers": bool(
            (goal and (
                goal.get("continuation_status") == "running"
                or goal.get("continuation_run_id")
            ))
            or any(not item["can_retarget"] for item in [
                {
                    "can_retarget": not (
                        automation.get("pending_execution_id")
                        and automation.get("next_run_at") is None
                    )
                }
                for automation in automations
            ])
            or any(
                item.get("status") != "active" or item.get("dirty")
                for item in worktrees
            )
        ),
    }


async def preview_session_project_move(
    *,
    container: Any,
    message_queue: Any,
    project_catalog: Any,
    thread_id: str,
    expected_updated_at: str,
    target_reference: dict[str, Any] | None,
    runtime: Any | None = None,
) -> dict[str, Any]:
    """Return a stable, content-minimized linked-object move preview."""
    target_context = project_catalog.normalize_context(target_reference)
    lease = None
    if runtime is None:
        lease = await container.acquire_runtime(purpose="request")
        runtime = lease.runtime
    claimed = False
    try:
        if not message_queue.begin_mutation_if_idle(thread_id):
            raise SessionProjectMoveBusy(thread_id)
        claimed = True
        saved = runtime.context_engine.sessions.load(thread_id)
        if saved.get("updated_at") is None or saved.get("metadata", {}).get("deleted"):
            raise FileNotFoundError(thread_id)
        if saved.get("updated_at") != expected_updated_at:
            raise SessionProjectMoveConflict(
                "Session changed after the move dialog opened; review and retry"
            )
        source = saved.get("state", {}).get("project_context") or {}
        if _project_id(source) == _project_id(target_context) and (
            _project_id(source) is not None or not source and not target_context
        ):
            raise SessionProjectMoveConflict("Session is already in the target project")
        if await runtime.checkpoints.conversation_has_open_run(thread_id):
            raise SessionProjectMoveRecoverable(thread_id)
        return {
            "type": "session_project_move_preview",
            "thread_id": thread_id,
            "expected_updated_at": expected_updated_at,
            "target_project_id": _project_id(target_context),
            **_public_preflight(_linked_snapshot(container, runtime, thread_id)),
        }
    finally:
        if claimed:
            message_queue.end_mutation(thread_id)
        if lease is not None:
            await container.release_runtime(lease)


async def orchestrate_session_project_move(
    *,
    container: Any,
    message_queue: Any,
    project_catalog: Any,
    thread_id: str,
    move_id: str,
    expected_updated_at: str,
    target_reference: dict[str, Any] | None,
    semantic_restart_goal: bool,
    retarget_automations: bool,
    remove_clean_worktrees: bool,
    runtime: Any | None = None,
) -> dict[str, Any]:
    """Resolve reviewed linked objects and complete one retry-safe project move."""
    target_context = project_catalog.normalize_context(target_reference)
    lease = None
    if runtime is None:
        lease = await container.acquire_runtime(purpose="request")
        runtime = lease.runtime
    claimed = False
    try:
        if not message_queue.begin_mutation_if_idle(thread_id):
            raise SessionProjectMoveBusy(thread_id)
        claimed = True
        sessions = runtime.context_engine.sessions
        saved = sessions.load(thread_id)
        if saved.get("updated_at") is None or saved.get("metadata", {}).get("deleted"):
            raise FileNotFoundError(thread_id)
        receipt = saved.get("metadata", {})
        exact_retry = receipt.get("project_move_id") == move_id
        target_project_id = _project_id(target_context)
        if exact_retry and receipt.get("project_move_target_project_id") != target_project_id:
            raise SessionProjectMoveConflict(
                "Move ID was already used for a different target project"
            )
        if not exact_retry and saved.get("updated_at") != expected_updated_at:
            raise SessionProjectMoveConflict(
                "Session changed after the move dialog opened; review and retry"
            )
        if await runtime.checkpoints.conversation_has_open_run(thread_id):
            raise SessionProjectMoveRecoverable(thread_id)

        source = saved.get("state", {}).get("project_context") or {}
        source_project_id = (
            receipt.get("project_move_source_project_id")
            if exact_retry
            else _project_id(source)
        )
        linked = _linked_snapshot(container, runtime, thread_id)
        goal = linked["goal"]
        automations = linked["automations"]
        worktrees = linked["worktrees"]

        goal_needs_prepare = bool(goal and goal.get("project_move_id") != move_id)
        automations_needing_prepare = [
            item for item in automations if item.get("project_move_id") != move_id
        ]
        if goal_needs_prepare and not semantic_restart_goal:
            raise SessionProjectMoveLinkedGoal(thread_id)
        if automations_needing_prepare and not retarget_automations:
            raise SessionProjectMoveLinkedAutomations(
                str(len(automations_needing_prepare))
            )
        if worktrees and not remove_clean_worktrees:
            raise SessionProjectMoveLinkedWorktrees(str(len(worktrees)))
        if goal_needs_prepare and (
            goal.get("continuation_status") == "running" or goal.get("continuation_run_id")
        ):
            raise SessionProjectMoveLinkedObjectBusy("goal")
        if any(
            item.get("pending_execution_id") and item.get("next_run_at") is None
            for item in automations_needing_prepare
        ):
            raise SessionProjectMoveLinkedObjectBusy("automation")
        unsafe_worktrees = [
            item
            for item in worktrees
            if item.get("status") != "active" or item.get("dirty")
        ]
        if unsafe_worktrees:
            raise SessionProjectMoveUnsafeWorktrees(str(len(unsafe_worktrees)))

        goal_changed = False
        if goal_needs_prepare:
            _, goal_changed = runtime.goal_store.prepare_project_move(
                thread_id,
                move_id=move_id,
                source_project_id=source_project_id,
                target_project_id=target_project_id,
            )
        prepared_automation_ids: list[str] = []
        for item in automations_needing_prepare:
            prepared, _ = container.automation_store.prepare_project_move(
                item["automation_id"],
                move_id=move_id,
                source_project_id=source_project_id,
                target_project_id=target_project_id,
                project_context=target_context,
            )
            prepared_automation_ids.append(prepared["automation_id"])
        removed_worktree_ids: list[str] = []
        for item in worktrees:
            removed = container.worktree_manager.remove(
                item["worktree_id"],
                delete_branch=False,
            )
            removed_worktree_ids.append(removed["worktree_id"])

        if exact_retry:
            moved, changed = saved, False
        else:
            moved, changed = sessions.move_project(
                thread_id,
                move_id=move_id,
                expected_updated_at=expected_updated_at,
                project_context=target_context,
            )
        finalized = container.automation_store.finalize_project_move(move_id)
        return {
            "session": moved,
            "changed": changed,
            "goal_semantic_restart": goal_changed,
            "prepared_automation_ids": prepared_automation_ids,
            "finalized_automations": [item["automation_id"] for item in finalized],
            "removed_worktree_ids": removed_worktree_ids,
        }
    finally:
        if claimed:
            message_queue.end_mutation(thread_id)
        if lease is not None:
            await container.release_runtime(lease)


async def move_session_project(
    *,
    container: Any,
    message_queue: Any,
    project_catalog: Any,
    thread_id: str,
    move_id: str,
    expected_updated_at: str,
    target_reference: dict[str, Any] | None,
    runtime: Any | None = None,
) -> tuple[dict[str, Any], bool]:
    """Rebind one idle task after proving all project-bound stores are clear."""
    target_context = project_catalog.normalize_context(target_reference)
    lease = None
    if runtime is None:
        lease = await container.acquire_runtime(purpose="request")
        runtime = lease.runtime
    claimed = False
    try:
        if not message_queue.begin_mutation_if_idle(thread_id):
            raise SessionProjectMoveBusy(thread_id)
        claimed = True
        sessions = runtime.context_engine.sessions
        saved = sessions.load(thread_id)
        if saved.get("updated_at") is None or saved.get("metadata", {}).get("deleted"):
            raise FileNotFoundError(thread_id)

        receipt = saved.get("metadata", {})
        target_project_id = str(target_context.get("project_id") or "") or None
        if receipt.get("project_move_id") == move_id:
            if receipt.get("project_move_target_project_id") != target_project_id:
                raise SessionProjectMoveConflict(
                    "Move ID was already used for a different target project"
                )
            return saved, False

        if await runtime.checkpoints.conversation_has_open_run(thread_id):
            raise SessionProjectMoveRecoverable(thread_id)
        if runtime.goal_store.unfinished(thread_id) is not None:
            raise SessionProjectMoveLinkedGoal(thread_id)
        automations = container.automation_store.for_thread(thread_id)
        if automations:
            raise SessionProjectMoveLinkedAutomations(str(len(automations)))
        worktrees = [
            item
            for item in container.worktree_manager.list(owner_id=thread_id)
            if item.get("owner_type") == "task" and item.get("status") != "removed"
        ]
        if worktrees:
            raise SessionProjectMoveLinkedWorktrees(str(len(worktrees)))
        return sessions.move_project(
            thread_id,
            move_id=move_id,
            expected_updated_at=expected_updated_at,
            project_context=target_context,
        )
    finally:
        if claimed:
            message_queue.end_mutation(thread_id)
        if lease is not None:
            await container.release_runtime(lease)

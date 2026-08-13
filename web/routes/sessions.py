"""Atomic task Session lifecycle routes."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request

from context.session_store import SessionProjectMoveConflict
from core.session_handoff import SessionHandoffError
from core.session_history import build_session_history_page
from core.session_lifecycle import (
    SessionForkBusy,
    SessionForkRecoverable,
    SessionHandoffBusy,
    SessionHandoffRecoverable,
    export_session_handoff,
    fork_session_snapshot,
    import_session_handoff,
)
from core.session_project_move import (
    SessionProjectMoveBusy,
    SessionProjectMoveLinkedAutomations,
    SessionProjectMoveLinkedGoal,
    SessionProjectMoveLinkedObjectBusy,
    SessionProjectMoveLinkedWorktrees,
    SessionProjectMoveRecoverable,
    SessionProjectMoveUnsafeWorktrees,
    orchestrate_session_project_move,
    preview_session_project_move,
)
from web.dependencies import AppServices
from web.schemas import (
    SessionForkRequest,
    SessionHandoffImportRequest,
    SessionProjectMovePreviewRequest,
    SessionProjectMoveRequest,
    SessionSidebarOrderRequest,
)
from web.session_views import project_effective_task_permissions


def create_sessions_router(services: AppServices) -> APIRouter:
    router = APIRouter()

    def project_move_target(payload: Any) -> dict[str, Any] | None:
        if payload.unbind:
            return None
        return {
            "project_path": payload.target_project_path,
            "project_id": payload.target_project_id,
            "project_host_id": payload.target_project_host_id,
            "portable_key": payload.target_portable_key,
            "relative_path": ".",
            "selected_files": [],
        }

    def project_move_target_error(exc: ValueError) -> HTTPException:
        message = str(exc)
        if message == "External project identity requires explicit local binding":
            return HTTPException(
                status_code=422,
                detail={
                    "code": "project_binding_required",
                    "message": "Select and confirm a local checkout before moving the task",
                },
            )
        if message == "External project binding portable key changed":
            return HTTPException(
                status_code=422,
                detail={
                    "code": "project_binding_changed",
                    "message": "The project binding changed; review and confirm it again",
                },
            )
        return HTTPException(
            status_code=422,
            detail={
                "code": "project_target_invalid",
                "message": "The selected target project is unavailable or invalid",
            },
        )

    @router.get("/api/history")
    def history(
        request: Request,
        limit: int = Query(default=20, ge=1, le=100),
        offset: int = Query(default=0, ge=0),
        include_archived: bool = False,
        archived_only: bool = False,
        query: str = Query(default="", max_length=200),
    ) -> dict[str, Any]:
        runtime = request.state.runtime
        sessions = runtime.context_engine.sessions
        summaries = sessions.list_session_summaries(
            include_archived=include_archived or archived_only,
            archived_only=archived_only,
            query=query,
        )
        return build_session_history_page(
            memory_records=runtime.memory.get_conversations(1000),
            session_summaries=summaries,
            deleted_thread_ids=sessions.deleted_thread_ids(),
            known_thread_ids=sessions.known_thread_ids(),
            goal_for_thread=runtime.goal_store.unfinished,
            permission_projector=lambda saved: project_effective_task_permissions(
                saved,
                services,
            ),
            limit=limit,
            offset=offset,
            archived_only=archived_only,
            query=query,
        )

    @router.post("/api/sessions/{thread_id}/fork", status_code=201)
    async def fork_session(
        thread_id: str,
        payload: SessionForkRequest,
        request: Request,
    ) -> dict[str, Any]:
        try:
            forked, forked_goal = await fork_session_snapshot(
                container=request.app.state.container,
                message_queue=services.message_queue,
                source_thread_id=thread_id,
                destination_thread_id=payload.thread_id,
                title=payload.title,
                runtime=request.state.runtime,
            )
        except SessionForkBusy as exc:
            raise HTTPException(
                status_code=409,
                detail="Active or queued sessions cannot be forked",
            ) from exc
        except SessionForkRecoverable as exc:
            raise HTTPException(
                status_code=409,
                detail="Recoverable sessions must be resumed or cancelled before forking",
            ) from exc
        except FileExistsError as exc:
            raise HTTPException(status_code=409, detail="Destination session already exists") from exc
        except ValueError as exc:
            raise project_move_target_error(exc) from exc
        if forked is None:
            raise HTTPException(status_code=404, detail="Source session not found")
        return {
            **project_effective_task_permissions(forked, services),
            "goal": forked_goal or {},
        }

    @router.post("/api/sessions/{thread_id}/sidebar-order")
    def reorder_session_sidebar(
        thread_id: str,
        payload: SessionSidebarOrderRequest,
        request: Request,
    ) -> dict[str, Any]:
        """Persist one relative move inside the task's current sidebar lane."""
        sessions = request.state.runtime.context_engine.sessions
        try:
            moved = sessions.reorder_sidebar(
                thread_id,
                before_thread_id=payload.before_thread_id,
                after_thread_id=payload.after_thread_id,
            )
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail="Task or anchor was not found") from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return {
            "type": "session_sidebar_order",
            "thread_id": thread_id,
            "sidebar_order": moved["metadata"]["sidebar_order"],
        }

    @router.post("/api/sessions/{thread_id}/project-move/preview")
    async def preview_session_move_to_project(
        thread_id: str,
        payload: SessionProjectMovePreviewRequest,
        request: Request,
    ) -> dict[str, Any]:
        try:
            return await preview_session_project_move(
                container=request.app.state.container,
                message_queue=services.message_queue,
                project_catalog=services.project_catalog,
                thread_id=thread_id,
                expected_updated_at=payload.expected_updated_at,
                target_reference=project_move_target(payload),
                runtime=request.state.runtime,
            )
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail="Task was not found") from exc
        except SessionProjectMoveBusy as exc:
            raise HTTPException(
                status_code=409,
                detail={"code": "task_busy", "message": "Task is running or queued"},
            ) from exc
        except SessionProjectMoveRecoverable as exc:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "recoverable_run",
                    "message": "Resume or cancel the recoverable run before moving this task",
                },
            ) from exc
        except SessionProjectMoveConflict as exc:
            raise HTTPException(
                status_code=409,
                detail={"code": "revision_conflict", "message": str(exc)},
            ) from exc
        except ValueError as exc:
            raise project_move_target_error(exc) from exc

    @router.post("/api/sessions/{thread_id}/project-move")
    async def move_session_to_project(
        thread_id: str,
        payload: SessionProjectMoveRequest,
        request: Request,
    ) -> dict[str, Any]:
        try:
            result = await orchestrate_session_project_move(
                container=request.app.state.container,
                message_queue=services.message_queue,
                project_catalog=services.project_catalog,
                thread_id=thread_id,
                move_id=payload.move_id,
                expected_updated_at=payload.expected_updated_at,
                target_reference=project_move_target(payload),
                semantic_restart_goal=payload.semantic_restart_goal,
                retarget_automations=payload.retarget_automations,
                remove_clean_worktrees=payload.remove_clean_worktrees,
                runtime=request.state.runtime,
            )
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail="Task was not found") from exc
        except SessionProjectMoveBusy as exc:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "task_busy",
                    "message": "Stop the task run and clear queued messages before moving it",
                },
            ) from exc
        except SessionProjectMoveRecoverable as exc:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "recoverable_run",
                    "message": "Resume or cancel the recoverable run before moving this task",
                },
            ) from exc
        except SessionProjectMoveLinkedGoal as exc:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "linked_goal",
                    "message": "Review and approve the Goal semantic restart before moving",
                },
            ) from exc
        except SessionProjectMoveLinkedAutomations as exc:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "linked_automations",
                    "message": "Review and approve Automation retargeting before moving",
                    "count": int(str(exc)),
                },
            ) from exc
        except SessionProjectMoveLinkedWorktrees as exc:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "linked_worktrees",
                    "message": "Review and approve clean worktree removal before moving",
                    "count": int(str(exc)),
                },
            ) from exc
        except SessionProjectMoveLinkedObjectBusy as exc:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "linked_object_busy",
                    "message": "A linked Goal or Automation is currently running",
                    "kind": str(exc),
                },
            ) from exc
        except SessionProjectMoveUnsafeWorktrees as exc:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "unsafe_worktrees",
                    "message": "Dirty, missing, or errored worktrees must be resolved manually",
                    "count": int(str(exc)),
                },
            ) from exc
        except SessionProjectMoveConflict as exc:
            raise HTTPException(
                status_code=409,
                detail={"code": "revision_conflict", "message": str(exc)},
            ) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {
            "type": "session_project_move",
            "changed": result["changed"],
            "task": project_effective_task_permissions(result["session"], services),
            "linked": {
                "goal_semantic_restart": result["goal_semantic_restart"],
                "prepared_automation_ids": result["prepared_automation_ids"],
                "finalized_automations": result["finalized_automations"],
                "removed_worktree_ids": result["removed_worktree_ids"],
            },
        }

    @router.get("/api/sessions/{thread_id}/handoff")
    async def export_handoff(
        thread_id: str,
        request: Request,
    ) -> dict[str, Any]:
        try:
            bundle = await export_session_handoff(
                container=request.app.state.container,
                message_queue=services.message_queue,
                project_catalog=services.project_catalog,
                source_thread_id=thread_id,
                runtime=request.state.runtime,
            )
        except SessionHandoffBusy as exc:
            raise HTTPException(status_code=409, detail="Active sessions cannot be handed off") from exc
        except SessionHandoffRecoverable as exc:
            raise HTTPException(
                status_code=409,
                detail="Recoverable sessions must be resumed or cancelled before handoff",
            ) from exc
        except (SessionHandoffError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if bundle is None:
            raise HTTPException(status_code=404, detail="Session not found")
        return {"type": "session_handoff", "bundle": bundle}

    @router.post("/api/session-handoffs/import")
    async def import_handoff(
        payload: SessionHandoffImportRequest,
        request: Request,
    ) -> dict[str, Any]:
        if not payload.confirmed:
            raise HTTPException(status_code=409, detail="Explicit import confirmation is required")
        try:
            imported, created = await import_session_handoff(
                container=request.app.state.container,
                message_queue=services.message_queue,
                project_catalog=services.project_catalog,
                bundle=payload.bundle,
                runtime=request.state.runtime,
            )
        except SessionHandoffBusy as exc:
            raise HTTPException(status_code=409, detail="Handoff destination is active") from exc
        except FileExistsError as exc:
            raise HTTPException(status_code=409, detail="Handoff destination identity conflicts") from exc
        except SessionHandoffError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except ValueError as exc:
            status = 409 if "explicit local binding" in str(exc) else 422
            raise HTTPException(status_code=status, detail=str(exc)) from exc
        return {
            "type": "session_handoff_import",
            "created": created,
            "task": project_effective_task_permissions(imported, services),
        }

    return router

"""Long-running Goal lifecycle routes bound to conversation tasks."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request

from core.goal_handoff import GoalHandoffError
from core.goal_handoff_lifecycle import (
    GoalHandoffBusy,
    export_goal_handoff,
    import_goal_handoff,
)
from core.goals import GoalTransitionError
from web.dependencies import AppServices
from web.schemas import (
    GoalActionRequest,
    GoalCreateRequest,
    GoalHandoffExportRequest,
    GoalHandoffImportRequest,
)
from web.session_views import project_effective_task_permissions


def create_goals_router(services: AppServices) -> APIRouter:
    router = APIRouter()

    def store(request: Request):
        return request.app.state.container.runtime.goal_store

    def reject_pending_handoff(
        thread_id: str,
        request: Request,
    ) -> None:
        session = request.app.state.container.runtime.context_engine.sessions.load(thread_id)
        status = session.get("metadata", {}).get("goal_handoff_status")
        if status == "pending":
            raise HTTPException(
                status_code=409,
                detail="Resolve the staged Goal handoff before changing this Goal",
            )

    @router.post("/api/threads/{thread_id}/goal", status_code=201)
    def create_goal(
        thread_id: str,
        payload: GoalCreateRequest,
        request: Request,
    ) -> dict[str, Any]:
        reject_pending_handoff(thread_id, request)
        try:
            created = services.message_queue.mutate_if_idle(
                thread_id,
                lambda: store(request).create(
                    thread_id,
                    payload.objective,
                    success_criteria=payload.success_criteria,
                    constraints=payload.constraints,
                    auto_continue=payload.auto_continue,
                    continuation_interval_seconds=payload.continuation_interval_seconds,
                    quiet_hours=payload.quiet_hours,
                    max_consecutive_rounds=payload.max_consecutive_rounds,
                    max_daily_rounds=payload.max_daily_rounds,
                    pause_conditions=payload.pause_conditions,
                ),
            )
            if created is None:
                raise HTTPException(
                    status_code=409,
                    detail="Task is active, queued, or changing project",
                )
            return created
        except GoalTransitionError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.get("/api/threads/{thread_id}/goal")
    def get_goal(thread_id: str, request: Request) -> dict[str, Any]:
        goal = store(request).current(thread_id)
        if goal is None:
            raise HTTPException(status_code=404, detail="Goal not found")
        return goal

    @router.get("/api/threads/{thread_id}/goal/events")
    def get_goal_events(thread_id: str, request: Request) -> dict[str, Any]:
        goal = store(request).current(thread_id)
        if goal is None:
            raise HTTPException(status_code=404, detail="Goal not found")
        return {"goal_id": goal["goal_id"], "events": store(request).events(goal["goal_id"])}

    @router.patch("/api/threads/{thread_id}/goal")
    def update_goal(
        thread_id: str,
        payload: GoalActionRequest,
        request: Request,
    ) -> dict[str, Any]:
        reject_pending_handoff(thread_id, request)
        goal_store = store(request)
        try:
            before = goal_store.unfinished(thread_id)
            if payload.action == "pause":
                updated = goal_store.pause(thread_id)
            elif payload.action == "resume":
                updated = goal_store.resume(thread_id)
            elif payload.action == "clear":
                updated = goal_store.clear(thread_id)
            elif payload.action == "configure":
                cadence_fields = (
                    "continuation_interval_seconds",
                    "quiet_hours",
                    "max_consecutive_rounds",
                    "max_daily_rounds",
                    "pause_conditions",
                )
                changes = {
                    field: getattr(payload, field)
                    for field in cadence_fields
                    if field in payload.model_fields_set
                }
                updated = goal_store.set_cadence(thread_id, **changes)
            else:
                updated = goal_store.edit(
                    thread_id,
                    objective=payload.objective,
                    success_criteria=payload.success_criteria,
                    constraints=payload.constraints,
                )
            run_id = None if before is None else before.get("continuation_run_id")
            if run_id and payload.action in {"pause", "clear", "edit"}:
                services.run_registry.cancel(str(run_id))
            return updated
        except GoalTransitionError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.post("/api/threads/{thread_id}/goal/handoff")
    async def prepare_goal_handoff(
        thread_id: str,
        payload: GoalHandoffExportRequest,
        request: Request,
    ) -> dict[str, Any]:
        if not payload.confirmed:
            raise HTTPException(
                status_code=409,
                detail="Explicit confirmation is required because the source Goal will pause",
            )
        try:
            result = await export_goal_handoff(
                container=request.app.state.container,
                message_queue=services.message_queue,
                project_catalog=services.project_catalog,
                source_thread_id=thread_id,
                runtime=request.state.runtime,
            )
        except GoalHandoffBusy as exc:
            raise HTTPException(status_code=409, detail="Active Goals cannot be handed off") from exc
        except GoalTransitionError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except (GoalHandoffError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if result is None:
            raise HTTPException(status_code=404, detail="Unfinished Goal or Session not found")
        bundle, source_goal = result
        return {
            "type": "goal_handoff",
            "bundle": bundle,
            "source_goal": source_goal,
        }

    @router.post("/api/goal-handoffs/import")
    async def import_foreign_goal(
        payload: GoalHandoffImportRequest,
        request: Request,
    ) -> dict[str, Any]:
        if not payload.confirmed:
            raise HTTPException(status_code=409, detail="Explicit import confirmation is required")
        try:
            session, goal, session_created, goal_created = await import_goal_handoff(
                container=request.app.state.container,
                message_queue=services.message_queue,
                project_catalog=services.project_catalog,
                bundle=payload.bundle,
                runtime=request.state.runtime,
            )
        except GoalHandoffBusy as exc:
            raise HTTPException(status_code=409, detail="Goal handoff destination is active") from exc
        except (GoalTransitionError, FileExistsError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except GoalHandoffError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except ValueError as exc:
            status = 409 if "explicit local binding" in str(exc) else 422
            raise HTTPException(status_code=status, detail=str(exc)) from exc
        return {
            "type": "goal_handoff_import",
            "session_created": session_created,
            "goal_created": goal_created,
            "task": project_effective_task_permissions(session, services),
            "goal": goal,
        }

    @router.delete("/api/sessions/{thread_id}/goal-handoff")
    def discard_goal_handoff(
        thread_id: str,
        request: Request,
        confirm: bool = Query(default=False),
    ) -> dict[str, Any]:
        if not confirm:
            raise HTTPException(status_code=409, detail="Explicit confirmation is required")
        try:
            session = request.app.state.container.runtime.context_engine.sessions
            discarded = session.discard_conflicting_goal_handoff(thread_id)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if discarded is None:
            raise HTTPException(status_code=404, detail="Session not found")
        return {
            "type": "goal_handoff_discarded",
            "thread_id": thread_id,
            "status": discarded["metadata"]["goal_handoff_status"],
        }

    return router

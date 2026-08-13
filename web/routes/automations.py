"""Scheduled task management and notification history routes."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException

from core.automation_wake import AutomationWakeError
from core.automations import AutomationBusyError, AutomationValidationError
from web.dependencies import AppServices
from web.schemas import (
    AutomationCreateRequest,
    AutomationToggleRequest,
    AutomationUpdateRequest,
    AutomationWakeRequest,
)


def create_automations_router(services: AppServices) -> APIRouter:
    router = APIRouter()
    store = services.container.automation_store

    def reconcile_wake() -> None:
        services.container.reconcile_wake()

    @router.get("/api/automation-wake")
    def automation_wake_status() -> dict[str, object]:
        return services.automation_wake.status()

    @router.put("/api/automation-wake")
    def update_automation_wake(payload: AutomationWakeRequest) -> dict[str, object]:
        try:
            return services.automation_wake.set_enabled(
                payload.enabled,
                next_wake_at=(
                    services.container.earliest_wake_at() if payload.enabled else None
                ),
            )
        except AutomationWakeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @router.get("/api/automations")
    def list_automations(include_completed: bool = True) -> dict[str, Any]:
        items = store.list(include_completed=include_completed)
        return {"items": items, "count": len(items)}

    @router.post("/api/automations", status_code=201)
    def create_automation(payload: AutomationCreateRequest) -> dict[str, Any]:
        try:
            project_context = services.project_catalog.normalize_context(
                payload.project_context
            )
            created = services.message_queue.mutate_if_idle(
                payload.thread_id,
                lambda: store.create(
                    name=payload.name,
                    prompt=payload.prompt,
                    thread_id=payload.thread_id,
                    schedule=payload.schedule,
                    timezone=payload.timezone,
                    project_context=project_context,
                    max_retries=payload.max_retries,
                    run_in_worktree=payload.run_in_worktree,
                    missed_run_policy=payload.missed_run_policy,
                    missed_grace_seconds=payload.missed_grace_seconds,
                    max_catch_up_runs=payload.max_catch_up_runs,
                    archive_on_success=payload.archive_on_success,
                ),
            )
            if created is None:
                raise HTTPException(
                    status_code=409,
                    detail="Task is active, queued, or changing project",
                )
            reconcile_wake()
            return created
        except (AutomationValidationError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.patch("/api/automations/{automation_id}")
    def toggle_automation(
        automation_id: str,
        payload: AutomationToggleRequest,
    ) -> dict[str, Any]:
        try:
            updated = store.set_enabled(automation_id, payload.enabled)
            reconcile_wake()
            return updated
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Automation not found") from exc
        except AutomationValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.put("/api/automations/{automation_id}")
    def update_automation(
        automation_id: str,
        payload: AutomationUpdateRequest,
    ) -> dict[str, Any]:
        try:
            changes = payload.model_dump(exclude_unset=True)
            if "project_context" in changes:
                changes["project_context"] = services.project_catalog.normalize_context(
                    changes["project_context"]
                )
            updated = store.update(automation_id, **changes)
            reconcile_wake()
            return updated
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Automation not found") from exc
        except AutomationBusyError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except (AutomationValidationError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.post("/api/automations/{automation_id}/run")
    async def run_automation_now(automation_id: str) -> dict[str, Any]:
        try:
            store.trigger_now(automation_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Automation not found") from exc
        except AutomationValidationError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        await services.container.automation_scheduler.run_due(automation_id=automation_id)
        return {"automation": store.get(automation_id), "runs": store.runs(automation_id, limit=1)}

    @router.get("/api/automations/{automation_id}/runs")
    def automation_runs(automation_id: str, limit: int = 50) -> dict[str, Any]:
        if store.get(automation_id) is None:
            raise HTTPException(status_code=404, detail="Automation not found")
        items = store.runs(automation_id, limit=limit)
        return {"items": items, "count": len(items)}

    @router.delete("/api/automations/{automation_id}", status_code=204)
    def delete_automation(automation_id: str):
        try:
            if not store.delete(automation_id):
                raise HTTPException(status_code=404, detail="Automation not found")
            reconcile_wake()
        except AutomationBusyError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @router.get("/api/notifications")
    def notifications(unread_only: bool = False, limit: int = 100) -> dict[str, Any]:
        items = store.notifications(unread_only=unread_only, limit=limit)
        return {"items": items, "count": len(items)}

    @router.post("/api/notifications/{notification_id}/read")
    def mark_notification_read(notification_id: str) -> dict[str, bool]:
        if not store.mark_notification_read(notification_id):
            raise HTTPException(status_code=404, detail="Notification not found")
        return {"read": True}

    return router

"""Task-scoped permission overlay routes."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request

from capabilities.permission_history import project_permission_event
from capabilities.permission_simulation import (
    simulate_permission_call,
    simulation_arguments,
)
from capabilities.task_permissions import normalize_task_permission_policy
from web.dependencies import AppServices
from web.schemas import (
    PermissionSimulationRequest,
    PermissionTemplateRequest,
    TaskPermissionRequest,
)


def create_task_permissions_router(services: AppServices) -> APIRouter:
    router = APIRouter()

    async def ensure_mutable(thread_id: str, request: Request) -> Any:
        runtime = request.app.state.container.runtime
        if await runtime.checkpoints.conversation_has_open_run(thread_id):
            raise HTTPException(
                status_code=409,
                detail="Active or recoverable sessions cannot change task permissions",
            )
        return runtime

    @router.put("/api/sessions/{thread_id}/permissions")
    async def update_task_permissions(
        thread_id: str,
        payload: TaskPermissionRequest,
        request: Request,
    ) -> dict[str, Any]:
        """Persist a narrowing overlay only while the task is idle."""
        runtime = await ensure_mutable(thread_id, request)
        permissions = services.capability_manager.snapshot()["permissions"]
        global_roots = permissions["roots"]
        try:
            policy = normalize_task_permission_policy(
                payload.model_dump(),
                global_roots,
            )
            updated = services.message_queue.mutate_if_idle(
                thread_id,
                lambda: runtime.context_engine.sessions.set_task_permissions(
                    thread_id,
                    policy,
                ),
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if updated is None:
            raise HTTPException(
                status_code=409,
                detail="Active or queued sessions cannot change task permissions",
            )
        return updated

    @router.delete("/api/sessions/{thread_id}/permissions")
    async def clear_task_permissions(
        thread_id: str,
        request: Request,
    ) -> dict[str, Any]:
        """Clear the overlay only while no run can resume with stale authority."""
        runtime = await ensure_mutable(thread_id, request)
        try:
            updated = services.message_queue.mutate_if_idle(
                thread_id,
                lambda: runtime.context_engine.sessions.clear_task_permissions(thread_id),
            )
        except ValueError as exc:
            raise HTTPException(status_code=410, detail=str(exc)) from exc
        if updated is None:
            raise HTTPException(
                status_code=409,
                detail="Active or queued sessions cannot change task permissions",
            )
        return updated

    def normalized_template(payload: PermissionTemplateRequest) -> dict[str, Any]:
        permissions = services.capability_manager.snapshot()["permissions"]
        global_roots = permissions["roots"]
        values = payload.model_dump()
        values.pop("name", None)
        return normalize_task_permission_policy(values, global_roots)

    @router.get("/api/permission-templates")
    def list_permission_templates() -> dict[str, Any]:
        items = services.capability_manager.permission_templates.list()
        return {"items": items, "count": len(items)}

    @router.post("/api/permission-templates")
    def create_permission_template(
        payload: PermissionTemplateRequest,
    ) -> dict[str, Any]:
        try:
            return services.capability_manager.permission_templates.create(
                payload.name,
                normalized_template(payload),
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.put("/api/permission-templates/{template_id}")
    def update_permission_template(
        template_id: str,
        payload: PermissionTemplateRequest,
    ) -> dict[str, Any]:
        try:
            item = services.capability_manager.permission_templates.update(
                template_id,
                payload.name,
                normalized_template(payload),
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if item is None:
            raise HTTPException(status_code=404, detail="Permission template not found")
        return item

    @router.delete("/api/permission-templates/{template_id}")
    def delete_permission_template(template_id: str) -> dict[str, bool]:
        deleted = services.capability_manager.permission_templates.delete(template_id)
        if not deleted:
            raise HTTPException(status_code=404, detail="Permission template not found")
        return {"deleted": True}

    @router.post(
        "/api/sessions/{thread_id}/permission-templates/{template_id}/apply"
    )
    async def apply_permission_template(
        thread_id: str,
        template_id: str,
        request: Request,
    ) -> dict[str, Any]:
        runtime = await ensure_mutable(thread_id, request)
        item = services.capability_manager.permission_templates.get(template_id)
        if item is None:
            raise HTTPException(status_code=404, detail="Permission template not found")
        permissions = services.capability_manager.snapshot()["permissions"]
        global_roots = permissions["roots"]
        try:
            policy = normalize_task_permission_policy(item["policy"], global_roots)
            updated = services.message_queue.mutate_if_idle(
                thread_id,
                lambda: runtime.context_engine.sessions.set_task_permissions(
                    thread_id,
                    policy,
                ),
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if updated is None:
            raise HTTPException(
                status_code=409,
                detail="Active or queued sessions cannot change task permissions",
            )
        return {"template": item, "session": updated}

    @router.post("/api/sessions/{thread_id}/permission-simulations")
    def simulate_task_permission(
        thread_id: str,
        payload: PermissionSimulationRequest,
        request: Request,
    ) -> dict[str, Any]:
        """Evaluate configured rules without signing a grant or running a tool."""
        runtime = request.app.state.container.runtime
        saved = runtime.context_engine.sessions.load(thread_id)
        if saved.get("metadata", {}).get("deleted"):
            raise HTTPException(status_code=410, detail="Session was permanently deleted")
        project_context = saved.get("state", {}).get("project_context") or {}
        root_aliases = []
        source = project_context.get("source_project_path")
        active = project_context.get("project_path")
        if project_context.get("worktree_id") and source and active:
            root_aliases.append((source, active))
        try:
            arguments = simulation_arguments(
                payload.tool_name,
                path=payload.path,
                program=payload.program,
                arguments=payload.arguments,
                working_directory=payload.working_directory,
            )
            result = simulate_permission_call(
                workspace=runtime.permission_workspace,
                global_roots=runtime.permission_roots,
                global_policy=runtime.permission_policy,
                task_policy=saved.get("metadata", {}).get("task_permissions"),
                tool_name=payload.tool_name,
                arguments=arguments,
                root_aliases=root_aliases,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {
            **result,
            "tool_name": payload.tool_name,
            "simulation_only": True,
        }

    @router.get("/api/sessions/{thread_id}/permission-events")
    def task_permission_events(
        thread_id: str,
        request: Request,
        scope: str | None = Query(default=None, pattern="^(task|global)$"),
        outcome: str | None = Query(default=None, max_length=50),
        code: str | None = Query(default=None, max_length=100),
        tool: str | None = Query(default=None, max_length=200),
        limit: int = Query(default=50, ge=1, le=200),
    ) -> dict[str, Any]:
        """Return value-free permission history filtered on the server."""
        saved = request.app.state.container.runtime.context_engine.sessions.load(
            thread_id
        )
        if saved.get("metadata", {}).get("deleted"):
            raise HTTPException(status_code=410, detail="Session was permanently deleted")
        events = [
            projected
            for event in saved.get("state", {}).get("permission_events", [])
            if (projected := project_permission_event(event)) is not None
            and (scope is None or projected.get("scope") == scope)
            and (outcome is None or projected.get("outcome") == outcome)
            and (code is None or projected.get("code") == code)
            and (tool is None or projected.get("tool") == tool)
        ]
        events.sort(
            key=lambda event: float(event.get("occurred_at") or 0),
            reverse=True,
        )
        return {"items": events[:limit], "count": min(len(events), limit)}

    return router

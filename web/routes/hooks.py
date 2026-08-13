"""Trusted plugin lifecycle Hook management routes."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request

from capabilities.plugins import PluginError
from core.capability_inventory import build_capability_inventory
from web.dependencies import AppServices
from web.schemas import (
    HookDebugExecuteRequest,
    HookDebugPreviewRequest,
    HookStateRequest,
    ProjectHookLayerTrustRequest,
)


def create_hooks_router(services: AppServices) -> APIRouter:
    router = APIRouter()

    @router.get("/api/capabilities")
    def capabilities(
        request: Request,
        project_path: str | None = Query(default=None, min_length=1, max_length=2000),
    ) -> dict[str, Any]:
        """Return the capability inventory for the selected authorized project."""
        try:
            project = (
                services.project_catalog.validate_project(project_path)
                if project_path
                else services.capability_manager.runtime_workspace
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        snapshot = services.capability_manager.snapshot(project_root=project)
        runtime = request.app.state.container.runtime
        snapshot["inventory"] = build_capability_inventory(
            snapshot,
            runtime_capabilities=runtime.capabilities,
            mcp_diagnostics=(
                runtime.mcp_bridge.diagnostics()
                if runtime.mcp_bridge is not None
                else None
            ),
            settings=services.settings,
        )
        snapshot["summary"]["inventory_total"] = len(snapshot["inventory"])
        snapshot["summary"]["inventory_ready"] = sum(
            item["health"] == "ready" for item in snapshot["inventory"]
        )
        return snapshot

    @router.put("/api/capabilities/hooks/project-layer/trust")
    async def trust_project_hook_layer(
        payload: ProjectHookLayerTrustRequest,
        request: Request,
    ) -> dict[str, Any]:
        try:
            project = services.project_catalog.validate_project(payload.project_path)
            result = services.capability_manager.set_project_hook_layer_trusted(
                project, payload.trusted
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(
                status_code=404, detail="Project Hook configuration not found"
            ) from exc
        transition = await request.app.state.container.reset(
            reason="project_hook_layer_trust_changed"
        )
        return {**result, "runtime_transition": transition}

    @router.post("/api/capabilities/hooks/{hook_id}/debug-preview")
    def preview_hook_debug(
        hook_id: str, payload: HookDebugPreviewRequest
    ) -> dict[str, Any]:
        try:
            project = services.project_catalog.validate_project(payload.project_path)
            return services.capability_manager.preview_hook_debug(
                hook_id,
                project_root=project,
                matcher_value=payload.matcher_value,
                sample_input=payload.sample_input,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Hook not found") from exc
        except PluginError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @router.post("/api/capabilities/hooks/debug-execute")
    async def execute_hook_debug(
        payload: HookDebugExecuteRequest,
    ) -> dict[str, Any]:
        try:
            project = services.project_catalog.validate_project(payload.project_path)
            return await services.capability_manager.execute_hook_debug(
                payload.preview_token, project_root=project
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Hook not found") from exc
        except PluginError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @router.put("/api/capabilities/hooks/{hook_id}")
    async def update_hook_state(
        hook_id: str,
        payload: HookStateRequest,
        request: Request,
    ) -> dict[str, Any]:
        try:
            project = (
                services.project_catalog.validate_project(payload.project_path)
                if payload.project_path
                else services.capability_manager.runtime_workspace
            )
            result = services.capability_manager.set_hook_state(
                hook_id,
                trusted=payload.trusted,
                enabled=payload.enabled,
                project_root=project,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Hook not found") from exc
        except PluginError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        transition = await request.app.state.container.reset(reason="plugin_hook_changed")
        return {**result, "runtime_transition": transition}

    return router

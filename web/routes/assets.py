"""Health, capability, project, and attachment routes."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse

from mobile.connector.qwen_asr import transcribe_audio
from web.dependencies import AppServices
from web.schemas import (
    AttachmentUploadRequest,
    LocalAttachmentRequest,
    LocalVoiceRequest,
    MCPServerRequest,
    PermissionConfigRequest,
    SkillToggleRequest,
)


def create_assets_router(services: AppServices) -> APIRouter:
    router = APIRouter()
    settings = services.settings
    attachment_store = services.attachment_store
    capability_manager = services.capability_manager
    project_catalog = services.project_catalog

    @router.get("/api/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @router.get("/api/capabilities")
    def capabilities() -> dict[str, Any]:
        """Return discovered Skills and configured MCP servers."""
        return capability_manager.snapshot()

    @router.get("/api/projects")
    def projects() -> dict[str, Any]:
        """List recognizable projects inside user-authorized roots."""
        items = project_catalog.projects()
        return {"items": items, "count": len(items)}

    @router.get("/api/projects/tree")
    def project_tree(
        project_path: str = Query(min_length=1, max_length=2000),
        relative_path: str = Query(default=".", max_length=2000),
    ) -> dict[str, Any]:
        """Return one lazy directory level for desktop and mobile clients."""
        try:
            return project_catalog.tree(project_path, relative_path)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.put("/api/capabilities/permissions")
    async def update_permissions(
        payload: PermissionConfigRequest,
        request: Request,
    ) -> dict[str, Any]:
        try:
            result = capability_manager.update_permissions(payload.model_dump())
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        transition = await request.app.state.container.reset(
            reason="permissions_changed",
        )
        return {**result, "runtime_transition": transition}

    @router.put("/api/capabilities/skills/{skill_id}")
    async def toggle_skill(
        skill_id: str,
        payload: SkillToggleRequest,
        request: Request,
    ) -> dict[str, Any]:
        try:
            result = capability_manager.set_skill_enabled(
                skill_id,
                payload.enabled,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        transition = await request.app.state.container.reset(
            reason="skill_toggled",
        )
        return {**result, "runtime_transition": transition}

    @router.post("/api/capabilities/mcp", status_code=201)
    async def add_mcp(
        payload: MCPServerRequest,
        request: Request,
    ) -> dict[str, Any]:
        try:
            result = capability_manager.add_mcp_server(payload.model_dump())
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        transition = await request.app.state.container.reset(
            reason="mcp_server_added",
        )
        return {**result, "runtime_transition": transition}

    @router.put("/api/capabilities/mcp/{server_id}")
    async def update_mcp(
        server_id: str,
        payload: MCPServerRequest,
        request: Request,
    ) -> dict[str, Any]:
        try:
            result = capability_manager.update_mcp_server(
                server_id,
                payload.model_dump(),
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        transition = await request.app.state.container.reset(
            reason="mcp_server_updated",
        )
        return {**result, "runtime_transition": transition}

    @router.delete("/api/capabilities/mcp/{server_id}", status_code=204)
    async def delete_mcp(server_id: str, request: Request) -> None:
        try:
            capability_manager.delete_mcp_server(server_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        await request.app.state.container.reset(reason="mcp_server_deleted")

    @router.post("/api/capabilities/mcp/{server_id}/test")
    def test_mcp(server_id: str) -> dict[str, Any]:
        try:
            return capability_manager.test_mcp_server(server_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @router.post("/api/attachments")
    def upload_attachment(payload: AttachmentUploadRequest) -> dict[str, Any]:
        """Validate and stage one attachment for a later AG-UI run."""
        try:
            return attachment_store.save(
                payload.filename,
                payload.content_type,
                payload.data_base64,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.post("/api/attachments/local")
    def upload_local_attachment(payload: LocalAttachmentRequest) -> dict[str, Any]:
        """Accept only connector files inside Bigbox's dedicated staging folder."""
        allowed_root = (settings.bigbox_memory_dir.resolve().parent / "remote_downloads").resolve()
        source = Path(payload.path).resolve()
        if source.parent != allowed_root:
            raise HTTPException(status_code=403, detail="Local attachment path is forbidden")
        try:
            return attachment_store.save_path(
                payload.filename,
                payload.content_type,
                source,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.get("/api/attachments/{attachment_id}/content")
    def attachment_content(attachment_id: str) -> FileResponse:
        try:
            metadata, path = attachment_store.content(attachment_id)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return FileResponse(
            path,
            media_type=str(metadata["content_type"]),
            filename=str(metadata["name"]),
            content_disposition_type="inline",
        )

    @router.post("/api/transcribe")
    def transcribe_local_voice(payload: LocalVoiceRequest) -> dict[str, str]:
        allowed_root = (settings.bigbox_memory_dir.resolve().parent / "remote_downloads").resolve()
        source = Path(payload.path).resolve()
        if source.parent != allowed_root:
            raise HTTPException(status_code=403, detail="Local voice path is forbidden")
        if not settings.qwen_api_key:
            raise HTTPException(status_code=503, detail="Qwen ASR is not configured")
        try:
            return {
                "text": transcribe_audio(
                    source,
                    api_key=settings.qwen_api_key,
                    base_url=settings.qwen_base_url,
                )
            }
        except (OSError, ValueError, RuntimeError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    return router

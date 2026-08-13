"""Health, capability, project, and attachment routes."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse

from capabilities.plugins import PluginError
from mobile.connector.qwen_asr import transcribe_audio
from web.dependencies import AppServices
from web.schemas import (
    AttachmentUploadRequest,
    LocalAttachmentRequest,
    LocalVoiceRequest,
    MarketplacePluginInstallRequest,
    MCPServerRequest,
    PermissionConfigRequest,
    PluginInstallRequest,
    PluginPublisherRequest,
    PluginPublisherRevokeRequest,
    PluginTrustRequest,
    ProjectProfileRequest,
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

    @router.get("/api/projects")
    def projects() -> dict[str, Any]:
        """List recognizable projects inside user-authorized roots."""
        items = project_catalog.projects()
        return {"items": items, "count": len(items)}

    @router.get("/api/projects/tree")
    def project_tree(
        project_path: str | None = Query(default=None, min_length=1, max_length=2000),
        project_id: str | None = Query(default=None, pattern="^project_[0-9a-f]{32}$"),
        project_host_id: str | None = Query(default=None, pattern="^host_[0-9a-f]{32}$"),
        portable_key: str | None = Query(default=None, pattern="^git_[0-9a-f]{64}$"),
        relative_path: str = Query(default=".", max_length=2000),
    ) -> dict[str, Any]:
        """Return one lazy directory level for desktop and mobile clients."""
        try:
            return project_catalog.tree(
                project_path,
                relative_path,
                project_id=project_id,
                project_host_id=project_host_id,
                portable_key=portable_key,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.get("/api/projects/profile")
    def project_profile(
        project_path: str | None = Query(default=None, min_length=1, max_length=2000),
        project_id: str | None = Query(default=None, pattern="^project_[0-9a-f]{32}$"),
        project_host_id: str | None = Query(default=None, pattern="^host_[0-9a-f]{32}$"),
        portable_key: str | None = Query(default=None, pattern="^git_[0-9a-f]{64}$"),
        relative_path: str = Query(default=".", max_length=2000),
        source_project_path: str | None = Query(default=None, max_length=2000),
    ) -> dict[str, Any]:
        """Return local defaults plus the exact effective AGENTS rule chain."""
        try:
            context = project_catalog.normalize_context(
                {
                    "project_path": project_path,
                    "project_id": project_id,
                    "project_host_id": project_host_id,
                    "portable_key": portable_key,
                    "relative_path": relative_path,
                    "source_project_path": source_project_path,
                }
            )
            documents = services.guidance_loader.load(
                context["project_path"],
                Path(context["project_path"]) / context["relative_path"],
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        root = Path(context["project_path"])
        rules = []
        for precedence, document in enumerate(documents, start=1):
            path = Path(document.path)
            rules.append(
                {
                    "path": document.path,
                    "scope": "project" if path == root or root in path.parents else "global",
                    "precedence": precedence,
                    "truncated": document.truncated,
                    "content": document.content,
                    "sha256": hashlib.sha256(document.content.encode("utf-8")).hexdigest(),
                    "editable_relative_path": (
                        path.parent.relative_to(root).as_posix() or "."
                    ) if root in path.parents else None,
                }
            )
        profile_path = context.get("source_project_path") or context["project_path"]
        profile = services.project_profiles.get(profile_path)
        return {
            **profile,
            "profile_project_path": profile_path,
            "project_name": context["project_name"],
            "project_id": context.get("project_id"),
            "project_host_id": context.get("project_host_id"),
            "portable_key": context.get("portable_key"),
            "relative_path": context["relative_path"],
            "rules": rules,
            "events": services.project_profiles.events(context["project_path"]),
            "guidance_events": services.project_profiles.guidance_events(
                context["project_path"]
            ),
        }

    @router.put("/api/projects/profile")
    def update_project_profile(payload: ProjectProfileRequest) -> dict[str, Any]:
        """Set a project default without writing into the selected repository."""
        try:
            project = project_catalog.validate_project(payload.project_path)
            profile = services.project_profiles.set_default_mode(
                project,
                payload.default_mode,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {**profile, "events": services.project_profiles.events(project)}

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

    @router.post("/api/capabilities/plugins/install", status_code=201)
    def install_plugin(payload: PluginInstallRequest) -> dict[str, Any]:
        try:
            return capability_manager.install_plugin(payload.source)
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except (OSError, ValueError, PluginError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.post("/api/capabilities/plugins/install-marketplace", status_code=201)
    def install_marketplace_plugin(payload: MarketplacePluginInstallRequest) -> dict[str, Any]:
        try:
            return capability_manager.install_marketplace_plugin(
                payload.marketplace_path, payload.plugin_name
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except (OSError, ValueError, PluginError, json.JSONDecodeError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    @router.put("/api/capabilities/plugins/{plugin_id}/trust")
    async def trust_plugin(
        plugin_id: str,
        payload: PluginTrustRequest,
        request: Request,
    ) -> dict[str, Any]:
        try:
            result = capability_manager.set_plugin_trusted(
                plugin_id, payload.trusted, method=payload.method
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Plugin not found") from exc
        except PluginError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        transition = await request.app.state.container.reset(reason="plugin_trust_changed")
        return {**result, "runtime_transition": transition}

    @router.post("/api/capabilities/plugin-publishers", status_code=201)
    async def add_plugin_publisher(
        payload: PluginPublisherRequest, request: Request
    ) -> dict[str, Any]:
        try:
            result = capability_manager.add_plugin_publisher(
                payload.label, payload.public_key
            )
        except PluginError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        transition = await request.app.state.container.reset(
            reason="plugin_publisher_added"
        )
        return {**result, "runtime_transition": transition}

    @router.delete("/api/capabilities/plugin-publishers/{key_id}")
    async def revoke_plugin_publisher(
        key_id: str,
        payload: PluginPublisherRevokeRequest,
        request: Request,
    ) -> dict[str, Any]:
        del payload
        try:
            result = capability_manager.revoke_plugin_publisher(key_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Publisher key not found") from exc
        transition = await request.app.state.container.reset(
            reason="plugin_publisher_revoked"
        )
        return {**result, "runtime_transition": transition}

    @router.put("/api/capabilities/plugins/{plugin_id}/enabled")
    async def enable_plugin(
        plugin_id: str,
        payload: SkillToggleRequest,
        request: Request,
    ) -> dict[str, Any]:
        try:
            result = capability_manager.set_plugin_enabled(plugin_id, payload.enabled)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Plugin not found") from exc
        except PluginError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        transition = await request.app.state.container.reset(reason="plugin_enabled_changed")
        return {**result, "runtime_transition": transition}

    @router.delete("/api/capabilities/plugins/{plugin_id}")
    async def remove_plugin(plugin_id: str, request: Request) -> dict[str, Any]:
        try:
            result = capability_manager.remove_plugin(plugin_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Plugin not found") from exc
        except PluginError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        transition = await request.app.state.container.reset(reason="plugin_removed")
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

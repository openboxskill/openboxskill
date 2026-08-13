"""Cross-host AGENTS rule exchange routes.

Bundles never write files directly: committing an import re-submits the
merged body through the same Build-mode, task-lock, permission-guarded
ProjectGuidanceEditor preview/apply chain as any reviewed rule edit.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request

from capabilities.permission_rules import PermissionRuleDenied
from capabilities.task_permissions import GlobalPermissionGuard, TaskPermissionGuard
from core.guidance_sync import (
    GuidanceSyncBindingRequired,
    GuidanceSyncConflictError,
    GuidanceSyncError,
)
from core.project_guidance_editor import GuidanceConflictError, ProjectGuidanceEditor
from web.dependencies import AppServices
from web.schemas import (
    ProjectGuidanceSyncCommitRequest,
    ProjectGuidanceSyncDiscardRequest,
    ProjectGuidanceSyncExportRequest,
    ProjectGuidanceSyncImportRequest,
)


def create_guidance_sync_router(services: AppServices) -> APIRouter:
    router = APIRouter()
    sync = services.guidance_sync
    editor = ProjectGuidanceEditor(services.guidance_loader)

    @router.post("/api/projects/guidance/sync/export", status_code=201)
    def export_project_guidance_sync(
        payload: ProjectGuidanceSyncExportRequest,
    ) -> dict[str, Any]:
        """Export one explicitly selected local rule version as a bundle."""
        try:
            context = services.project_catalog.normalize_context(
                {
                    "project_path": payload.project_path,
                    "project_id": payload.project_id,
                    "project_host_id": payload.project_host_id,
                    "portable_key": payload.portable_key,
                    "relative_path": payload.relative_path,
                }
            )
            project = Path(context["project_path"])
            directory = context["relative_path"]
            relative = (
                payload.filename
                if directory == "."
                else f"{directory}/{payload.filename}"
            )
            bundle = sync.export_bundle(
                project,
                relative_path=relative,
                base_version_id=payload.base_version_id,
                base_sha256=payload.base_sha256,
                base_current=payload.base_current,
                share_content=payload.share_content,
            )
        except (OSError, UnicodeError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"type": "guidance_sync_export", "bundle": bundle}

    @router.post("/api/projects/guidance/sync/imports", status_code=201)
    def import_project_guidance_sync(
        payload: ProjectGuidanceSyncImportRequest,
    ) -> dict[str, Any]:
        """Parse and classify one bundle; retries return the same record."""
        try:
            record = sync.import_bundle(payload.bundle)
        except GuidanceSyncBindingRequired as exc:
            items = [
                {
                    key: item[key]
                    for key in (
                        "name",
                        "kind",
                        "current",
                        "project_id",
                        "project_host_id",
                        "portable_key",
                    )
                }
                for item in services.project_catalog.projects()
                if item.get("portable_key") == exc.portable_key
            ]
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "guidance_binding_required",
                    "portable_key": exc.portable_key,
                    "items": items,
                    "requires_selection": True,
                },
            ) from exc
        except (OSError, UnicodeError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"type": "guidance_sync_import", "import": record}

    @router.get("/api/projects/guidance/sync/imports")
    def project_guidance_sync_imports(
        limit: int = Query(default=50, ge=1, le=100),
    ) -> dict[str, Any]:
        """List content-free import records and their merge status."""
        items = sync.imports(limit=limit)
        return {
            "type": "guidance_sync_imports",
            "items": items,
            "count": len(items),
        }

    @router.get("/api/projects/guidance/sync/imports/{import_id}")
    def project_guidance_sync_import(import_id: str) -> dict[str, Any]:
        """Read one import including the shared body for local conflict review."""
        record = sync.import_record(import_id, include_content=True)
        if record is None:
            raise HTTPException(
                status_code=404, detail="Guidance sync import not found"
            )
        return {"type": "guidance_sync_import", "import": record}

    @router.post("/api/projects/guidance/sync/imports/{import_id}/discard")
    def discard_project_guidance_sync(
        import_id: str, payload: ProjectGuidanceSyncDiscardRequest
    ) -> dict[str, Any]:
        """Explicitly discard one pending import; recovery keeps it pending."""
        try:
            record = sync.discard_import(import_id)
        except GuidanceSyncError as exc:
            status = 404 if "not found" in str(exc) else 422
            raise HTTPException(status_code=status, detail=str(exc)) from exc
        return {
            "type": "guidance_sync_discard",
            "import": record,
        }

    @router.get("/api/projects/guidance/sync/receipts")
    def project_guidance_sync_receipts(
        limit: int = Query(default=50, ge=1, le=100),
    ) -> dict[str, Any]:
        """List value-free sync receipts; never rule content or local paths."""
        items = sync.receipts(limit=limit)
        return {
            "type": "guidance_sync_receipts",
            "items": items,
            "count": len(items),
        }

    @router.post("/api/projects/guidance/sync/imports/{import_id}/commit")
    async def commit_project_guidance_sync(
        import_id: str,
        payload: ProjectGuidanceSyncCommitRequest,
        request: Request,
    ) -> dict[str, Any]:
        """Commit a pending import through the guarded editor preview/apply chain."""
        runtime = request.app.state.container.runtime
        if await runtime.checkpoints.conversation_has_open_run(payload.thread_id):
            raise HTTPException(
                status_code=409,
                detail="Active or recoverable sessions cannot edit project rules",
            )

        def commit_if_authorized() -> dict[str, Any]:
            saved = runtime.context_engine.sessions.load(payload.thread_id)
            metadata = saved.get("metadata", {})
            if metadata.get("deleted"):
                raise HTTPException(
                    status_code=410, detail="Session was permanently deleted"
                )
            plan = sync.prepare_commit(import_id, payload.resolved_content)
            context = {"project_path": str(plan["project_path"])}
            project_default = services.project_profiles.configured_mode_for_context(
                context
            )
            effective_mode = (
                metadata.get("collaboration_mode", "build")
                if metadata.get("collaboration_mode_source") == "user"
                else (project_default or "build")
            )
            if effective_mode != "build":
                raise HTTPException(
                    status_code=403,
                    detail="Plan mode cannot edit project rules; switch this task to Build",
                )
            arguments = {"relative_path": str(plan["target"])}
            TaskPermissionGuard(
                runtime.permission_workspace,
                runtime.permission_roots,
                metadata.get("task_permissions"),
            ).check_tool("write_workspace_file", arguments)
            GlobalPermissionGuard(
                runtime.permission_workspace,
                runtime.permission_roots,
                runtime.permission_policy,
            ).check_tool("write_workspace_file", arguments)
            return sync.commit(
                import_id,
                editor=editor,
                thread_id=payload.thread_id,
                resolved_content=payload.resolved_content,
            )

        try:
            result = services.message_queue.mutate_if_idle(
                payload.thread_id, commit_if_authorized
            )
        except GuidanceSyncConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except GuidanceConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except PermissionRuleDenied as exc:
            raise HTTPException(status_code=403, detail=exc.decision.to_dict()) from exc
        except GuidanceSyncError as exc:
            status = 404 if "not found" in str(exc) else 422
            raise HTTPException(status_code=status, detail=str(exc)) from exc
        except (OSError, UnicodeError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if result is None:
            raise HTTPException(
                status_code=409,
                detail="Active or queued sessions cannot edit project rules",
            )
        return {"type": "guidance_sync_commit", **result}

    return router

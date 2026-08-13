"""Reviewed project AGENTS rule editing routes."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request

from capabilities.permission_rules import PermissionRuleDenied
from capabilities.task_permissions import GlobalPermissionGuard, TaskPermissionGuard
from core.project_guidance_editor import GuidanceConflictError, ProjectGuidanceEditor
from web.dependencies import AppServices
from web.schemas import (
    ProjectGuidanceApplyRequest,
    ProjectGuidanceHistoryDeleteRequest,
    ProjectGuidancePreviewRequest,
)


def create_project_guidance_router(services: AppServices) -> APIRouter:
    router = APIRouter()
    editor = ProjectGuidanceEditor(services.guidance_loader)

    def target_for(payload: ProjectGuidancePreviewRequest) -> tuple[dict[str, Any], Path]:
        context = services.project_catalog.normalize_context(
            {
                "project_path": payload.project_path,
                "project_id": payload.project_id,
                "project_host_id": payload.project_host_id,
                "portable_key": payload.portable_key,
                "relative_path": payload.relative_path,
                "source_project_path": payload.source_project_path,
                "source_project_id": payload.source_project_id,
                "source_project_host_id": payload.source_project_host_id,
                "source_portable_key": payload.source_portable_key,
            }
        )
        project = Path(context["project_path"])
        return context, editor.target(
            project, project / context["relative_path"], payload.filename
        )

    @router.get("/api/projects/guidance/file")
    def project_guidance_file(
        project_path: str | None = Query(default=None, min_length=1, max_length=2000),
        project_id: str | None = Query(default=None, pattern="^project_[0-9a-f]{32}$"),
        project_host_id: str | None = Query(default=None, pattern="^host_[0-9a-f]{32}$"),
        portable_key: str | None = Query(default=None, pattern="^git_[0-9a-f]{64}$"),
        relative_path: str = Query(default=".", max_length=2000),
        filename: str = Query(pattern="^(AGENTS\\.md|AGENTS\\.override\\.md)$"),
    ) -> dict[str, Any]:
        """Read exactly one editable project rule; global rules stay read-only."""
        try:
            context = services.project_catalog.normalize_context(
                {
                    "project_path": project_path,
                    "project_id": project_id,
                    "project_host_id": project_host_id,
                    "portable_key": portable_key,
                    "relative_path": relative_path,
                }
            )
            project = Path(context["project_path"])
            target = editor.target(project, project / context["relative_path"], filename)
            return editor.inspect(target)
        except (OSError, UnicodeError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.get("/api/projects/guidance/history")
    def project_guidance_history(
        project_path: str | None = Query(default=None, min_length=1, max_length=2000),
        project_id: str | None = Query(default=None, pattern="^project_[0-9a-f]{32}$"),
        project_host_id: str | None = Query(default=None, pattern="^host_[0-9a-f]{32}$"),
        portable_key: str | None = Query(default=None, pattern="^git_[0-9a-f]{64}$"),
        relative_path: str = Query(default=".", max_length=2000),
        filename: str = Query(pattern="^(AGENTS\\.md|AGENTS\\.override\\.md)$"),
        limit: int = Query(default=50, ge=1, le=100),
    ) -> dict[str, Any]:
        """List bounded version metadata without returning stored rule text."""
        try:
            context = services.project_catalog.normalize_context(
                {
                    "project_path": project_path,
                    "project_id": project_id,
                    "project_host_id": project_host_id,
                    "portable_key": portable_key,
                    "relative_path": relative_path,
                }
            )
            project = Path(context["project_path"])
            target = editor.target(project, project / context["relative_path"], filename)
            items = services.project_profiles.guidance_versions(
                project, target, limit=limit
            )
            return {
                "path": str(target),
                "items": items,
                "count": len(items),
                "events": services.project_profiles.guidance_history_events(
                    project, target
                ),
            }
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.get("/api/projects/guidance/history/{version_id}")
    def project_guidance_version(
        version_id: str,
        project_path: str | None = Query(default=None, min_length=1, max_length=2000),
        project_id: str | None = Query(default=None, pattern="^project_[0-9a-f]{32}$"),
        project_host_id: str | None = Query(default=None, pattern="^host_[0-9a-f]{32}$"),
        portable_key: str | None = Query(default=None, pattern="^git_[0-9a-f]{64}$"),
        relative_path: str = Query(default=".", max_length=2000),
        filename: str = Query(pattern="^(AGENTS\\.md|AGENTS\\.override\\.md)$"),
    ) -> dict[str, Any]:
        """Read one explicitly selected local version for diff-based restoration."""
        try:
            context = services.project_catalog.normalize_context(
                {
                    "project_path": project_path,
                    "project_id": project_id,
                    "project_host_id": project_host_id,
                    "portable_key": portable_key,
                    "relative_path": relative_path,
                }
            )
            project = Path(context["project_path"])
            target = editor.target(project, project / context["relative_path"], filename)
            item = services.project_profiles.guidance_version(
                project, target, version_id
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if item is None:
            raise HTTPException(status_code=404, detail="Project guidance version not found")
        return item

    def deletion_target(
        payload: ProjectGuidanceHistoryDeleteRequest,
    ) -> tuple[Path, Path]:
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
        return project, editor.target(
            project, project / context["relative_path"], payload.filename
        )

    @router.delete("/api/projects/guidance/history/{version_id}")
    def delete_project_guidance_version(
        version_id: str,
        payload: ProjectGuidanceHistoryDeleteRequest,
    ) -> dict[str, Any]:
        """Delete one exact local recovery version after explicit confirmation."""
        try:
            project, target = deletion_target(payload)
            event = services.project_profiles.delete_guidance_version(
                project, target, version_id
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if event is None:
            raise HTTPException(status_code=404, detail="Project guidance version not found")
        return {"deleted": True, "event": event}

    @router.delete("/api/projects/guidance/history")
    def clear_project_guidance_history(
        payload: ProjectGuidanceHistoryDeleteRequest,
    ) -> dict[str, Any]:
        """Clear local recovery material for one exact rule file only."""
        try:
            project, target = deletion_target(payload)
            event = services.project_profiles.clear_guidance_versions(project, target)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"deleted": True, "event": event}

    @router.post("/api/projects/guidance/preview")
    def preview_project_guidance(
        payload: ProjectGuidancePreviewRequest,
    ) -> dict[str, Any]:
        """Return a unified diff without mutating project or runtime state."""
        try:
            _context, target = target_for(payload)
            return editor.preview(
                target, payload.content, payload.expected_sha256, payload.thread_id
            )
        except GuidanceConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except (OSError, UnicodeError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.post("/api/projects/guidance/apply")
    async def apply_project_guidance(
        payload: ProjectGuidanceApplyRequest,
        request: Request,
    ) -> dict[str, Any]:
        """Apply a confirmed edit through task/global permission and idle guards."""
        runtime = request.app.state.container.runtime
        if await runtime.checkpoints.conversation_has_open_run(payload.thread_id):
            raise HTTPException(
                status_code=409,
                detail="Active or recoverable sessions cannot edit project rules",
            )
        try:
            context, target = target_for(payload)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        def apply_if_authorized() -> dict[str, Any]:
            saved = runtime.context_engine.sessions.load(payload.thread_id)
            metadata = saved.get("metadata", {})
            if metadata.get("deleted"):
                raise HTTPException(status_code=410, detail="Session was permanently deleted")
            project_default = services.project_profiles.configured_mode_for_context(context)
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
            aliases = []
            if context.get("worktree_id") and context.get("source_project_path"):
                aliases.append((context["source_project_path"], context["project_path"]))
            arguments = {"relative_path": str(target)}
            TaskPermissionGuard(
                runtime.permission_workspace,
                runtime.permission_roots,
                metadata.get("task_permissions"),
                root_aliases=aliases,
            ).check_tool("write_workspace_file", arguments)
            GlobalPermissionGuard(
                runtime.permission_workspace,
                runtime.permission_roots,
                runtime.permission_policy,
            ).check_tool("write_workspace_file", arguments)
            result = editor.apply(
                target,
                payload.content,
                payload.expected_sha256,
                payload.thread_id,
                payload.preview_token,
            )
            if result["changed"]:
                before_content = result.pop("_before_content")
                after_content = result.pop("_after_content")
                services.project_profiles.record_guidance_versions(
                    context["project_path"],
                    thread_id=payload.thread_id,
                    target_path=target,
                    versions=[
                        (result["before_sha256"], before_content),
                        (result["after_sha256"], after_content),
                    ],
                )
                result["event"] = services.project_profiles.record_guidance_edit(
                    context["project_path"],
                    thread_id=payload.thread_id,
                    target_path=target,
                    before_sha256=result["before_sha256"],
                    after_sha256=result["after_sha256"],
                )
            return result

        try:
            result = services.message_queue.mutate_if_idle(
                payload.thread_id, apply_if_authorized
            )
        except GuidanceConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except PermissionRuleDenied as exc:
            raise HTTPException(status_code=403, detail=exc.decision.to_dict()) from exc
        except (OSError, UnicodeError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if result is None:
            raise HTTPException(
                status_code=409,
                detail="Active or queued sessions cannot edit project rules",
            )
        return result

    return router

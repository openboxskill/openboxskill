"""Stack conflict preview, isolated conflict resolution, and check recovery routes."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException

from core.worktrees import WorktreeError
from web.dependencies import AppServices
from web.schemas import (
    WorktreePullRequestConflictResolveRequest,
    WorktreePullRequestConflictWorkspaceRequest,
    WorktreePullRequestStackConflictPreviewRequest,
)


def create_worktree_conflicts_router(services: AppServices) -> APIRouter:
    router = APIRouter()
    manager = services.container.worktree_manager

    def delivery_error(exc: Exception) -> HTTPException:
        if isinstance(exc, KeyError):
            return HTTPException(status_code=404, detail="Worktree not found")
        if isinstance(exc, ValueError):
            return HTTPException(status_code=422, detail=str(exc))
        return HTTPException(status_code=409, detail=str(exc))

    @router.post("/api/pull-requests/managed/stack/conflict-preview")
    def managed_pull_request_stack_conflict_preview(
        payload: WorktreePullRequestStackConflictPreviewRequest,
    ) -> dict[str, Any]:
        try:
            return manager.pull_request_stack_conflict_preview(
                [item.model_dump() for item in payload.items], method=payload.method
            )
        except (KeyError, ValueError, WorktreeError, PermissionError) as exc:
            raise delivery_error(exc) from exc

    @router.post("/api/worktrees/{worktree_id}/pull-request/conflicts/workspace")
    def pull_request_conflict_workspace(
        worktree_id: str,
        payload: WorktreePullRequestConflictWorkspaceRequest,
    ) -> dict[str, Any]:
        try:
            return manager.open_pull_request_conflict_workspace(
                worktree_id,
                remote=payload.remote,
                head_remote=payload.head_remote,
                method=payload.method,
            )
        except (KeyError, ValueError, WorktreeError, PermissionError) as exc:
            raise delivery_error(exc) from exc

    @router.post("/api/worktrees/{worktree_id}/pull-request/conflicts/resolve")
    def pull_request_conflict_resolve(
        worktree_id: str,
        payload: WorktreePullRequestConflictResolveRequest,
    ) -> dict[str, Any]:
        try:
            return manager.resolve_pull_request_conflict(
                worktree_id,
                conflict_worktree_id=payload.conflict_worktree_id,
                expected_head_oid=payload.expected_head_oid,
                remote=payload.remote,
                head_remote=payload.head_remote,
                method=payload.method,
                test_command=payload.test_command,
                approved=payload.approved,
                refresh_items=(
                    [item.model_dump() for item in payload.refresh_items]
                    if payload.refresh_items is not None
                    else None
                ),
                refresh_method=payload.refresh_method,
            )
        except (KeyError, ValueError, WorktreeError, PermissionError) as exc:
            raise delivery_error(exc) from exc

    @router.get("/api/worktrees/{worktree_id}/pull-request/check-recovery")
    def pull_request_check_recovery(
        worktree_id: str,
        remote: str = "origin",
        head_remote: str | None = None,
    ) -> dict[str, Any]:
        try:
            return manager.pull_request_check_recovery(
                worktree_id, remote=remote, head_remote=head_remote
            )
        except (KeyError, ValueError, WorktreeError, PermissionError) as exc:
            raise delivery_error(exc) from exc

    return router

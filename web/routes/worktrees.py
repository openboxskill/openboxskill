"""Managed Git worktree lifecycle routes."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query

from core.worktrees import WorktreeDirtyError, WorktreeError
from web.dependencies import AppServices
from web.schemas import (
    WorktreeCommitRequest,
    WorktreeCreateRequest,
    WorktreePathsRequest,
    WorktreePullRequestBatchCollaborationRequest,
    WorktreePullRequestBatchStatusRequest,
    WorktreePullRequestBranchUpdateRequest,
    WorktreePullRequestCollaborationRequest,
    WorktreePullRequestDequeueRequest,
    WorktreePullRequestFileViewedRequest,
    WorktreePullRequestMergeGroupRetryRequest,
    WorktreePullRequestMergeRequest,
    WorktreePullRequestQueueRequest,
    WorktreePullRequestRequest,
    WorktreePullRequestReviewThreadRequest,
    WorktreePullRequestStackPlanRequest,
    WorktreePullRequestStackRefreshRequest,
    WorktreePullRequestUpdateRequest,
    WorktreePushRequest,
)


def create_worktrees_router(services: AppServices) -> APIRouter:
    router = APIRouter()
    manager = services.container.worktree_manager

    @router.get("/api/worktrees")
    def list_worktrees(owner_id: str | None = None) -> dict[str, Any]:
        items = manager.list(owner_id=owner_id)
        return {"items": items, "count": len(items)}

    @router.post("/api/worktrees", status_code=201)
    def create_worktree(payload: WorktreeCreateRequest) -> dict[str, Any]:
        try:
            context = services.project_catalog.normalize_context(payload.project_context)
            if not context.get("project_path"):
                raise ValueError("A Git project is required")
            created = services.message_queue.mutate_if_idle(
                payload.thread_id,
                lambda: manager.create(
                    owner_type="task",
                    owner_id=payload.thread_id,
                    execution_id=payload.execution_id,
                    project_path=context["project_path"],
                    base_ref=payload.base_ref,
                ),
            )
            if created is None:
                raise HTTPException(
                    status_code=409,
                    detail="Task is active, queued, or changing project",
                )
            return created
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except (ValueError, WorktreeError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    def delivery_error(exc: Exception) -> HTTPException:
        if isinstance(exc, KeyError):
            return HTTPException(status_code=404, detail="Worktree not found")
        if isinstance(exc, ValueError):
            return HTTPException(status_code=422, detail=str(exc))
        return HTTPException(status_code=409, detail=str(exc))

    @router.get("/api/worktrees/{worktree_id}/status")
    def git_status(worktree_id: str) -> dict[str, Any]:
        try:
            return manager.status(worktree_id)
        except (KeyError, ValueError, WorktreeError) as exc:
            raise delivery_error(exc) from exc

    @router.get("/api/worktrees/{worktree_id}/diff")
    def git_diff(
        worktree_id: str,
        staged: bool = False,
        paths: Annotated[list[str] | None, Query()] = None,
    ) -> dict[str, Any]:
        try:
            return manager.diff(worktree_id, staged=staged, paths=paths)
        except (KeyError, ValueError, WorktreeError) as exc:
            raise delivery_error(exc) from exc

    @router.get("/api/worktrees/{worktree_id}/actions")
    def git_actions(worktree_id: str) -> dict[str, Any]:
        try:
            items = manager.actions(worktree_id)
            return {"items": items, "count": len(items)}
        except (KeyError, ValueError, WorktreeError) as exc:
            raise delivery_error(exc) from exc

    @router.post("/api/worktrees/{worktree_id}/stage")
    def git_stage(worktree_id: str, payload: WorktreePathsRequest) -> dict[str, Any]:
        try:
            return manager.stage(worktree_id, payload.paths)
        except (KeyError, ValueError, WorktreeError) as exc:
            raise delivery_error(exc) from exc

    @router.post("/api/worktrees/{worktree_id}/unstage")
    def git_unstage(worktree_id: str, payload: WorktreePathsRequest) -> dict[str, Any]:
        try:
            return manager.unstage(worktree_id, payload.paths)
        except (KeyError, ValueError, WorktreeError) as exc:
            raise delivery_error(exc) from exc

    @router.post("/api/worktrees/{worktree_id}/commit")
    def git_commit(worktree_id: str, payload: WorktreeCommitRequest) -> dict[str, Any]:
        try:
            return manager.commit(worktree_id, payload.message)
        except (KeyError, ValueError, WorktreeError) as exc:
            raise delivery_error(exc) from exc

    @router.post("/api/worktrees/{worktree_id}/push")
    def git_push(worktree_id: str, payload: WorktreePushRequest) -> dict[str, Any]:
        try:
            return manager.push(
                worktree_id,
                remote=payload.remote,
                set_upstream=payload.set_upstream,
            )
        except (KeyError, ValueError, WorktreeError) as exc:
            raise delivery_error(exc) from exc

    @router.post("/api/worktrees/{worktree_id}/pull-request")
    def git_pull_request(
        worktree_id: str,
        payload: WorktreePullRequestRequest,
    ) -> dict[str, Any]:
        try:
            return manager.create_pull_request(
                worktree_id,
                title=payload.title,
                body=payload.body,
                base=payload.base,
                remote=payload.remote,
                head_remote=payload.head_remote,
                draft=payload.draft,
            )
        except (KeyError, ValueError, WorktreeError) as exc:
            raise delivery_error(exc) from exc

    @router.get("/api/worktrees/{worktree_id}/pull-request")
    def git_pull_request_status(
        worktree_id: str,
        remote: str = "origin",
        head_remote: str | None = None,
    ) -> dict[str, Any]:
        try:
            return manager.pull_request_status(
                worktree_id, remote=remote, head_remote=head_remote
            )
        except (KeyError, ValueError, WorktreeError) as exc:
            raise delivery_error(exc) from exc

    @router.patch("/api/worktrees/{worktree_id}/pull-request")
    def git_pull_request_update(
        worktree_id: str,
        payload: WorktreePullRequestUpdateRequest,
    ) -> dict[str, Any]:
        try:
            return manager.update_pull_request(
                worktree_id,
                title=payload.title,
                body=payload.body,
                base=payload.base,
                remote=payload.remote,
                head_remote=payload.head_remote,
            )
        except (KeyError, ValueError, WorktreeError) as exc:
            raise delivery_error(exc) from exc

    @router.post("/api/worktrees/{worktree_id}/pull-request/merge")
    def git_pull_request_merge(
        worktree_id: str,
        payload: WorktreePullRequestMergeRequest,
    ) -> dict[str, Any]:
        try:
            return manager.merge_pull_request(
                worktree_id,
                expected_head_oid=payload.expected_head_oid,
                method=payload.method,
                delete_branch=payload.delete_branch,
                remote=payload.remote,
                head_remote=payload.head_remote,
            )
        except (KeyError, ValueError, WorktreeError) as exc:
            raise delivery_error(exc) from exc

    @router.post("/api/worktrees/{worktree_id}/pull-request/update-branch")
    def git_pull_request_branch_update(
        worktree_id: str,
        payload: WorktreePullRequestBranchUpdateRequest,
    ) -> dict[str, Any]:
        try:
            return manager.update_pull_request_branch(
                worktree_id,
                expected_head_oid=payload.expected_head_oid,
                method=payload.method,
                remote=payload.remote,
                head_remote=payload.head_remote,
            )
        except (KeyError, ValueError, WorktreeError) as exc:
            raise delivery_error(exc) from exc

    @router.patch("/api/worktrees/{worktree_id}/pull-request/collaboration")
    def git_pull_request_collaboration_update(
        worktree_id: str,
        payload: WorktreePullRequestCollaborationRequest,
    ) -> dict[str, Any]:
        try:
            return manager.update_pull_request_collaboration(
                worktree_id,
                expected_head_oid=payload.expected_head_oid,
                add_reviewers=payload.add_reviewers,
                remove_reviewers=payload.remove_reviewers,
                add_labels=payload.add_labels,
                remove_labels=payload.remove_labels,
                milestone=payload.milestone,
                clear_milestone=payload.clear_milestone,
                remote=payload.remote,
                head_remote=payload.head_remote,
            )
        except (KeyError, ValueError, WorktreeError) as exc:
            raise delivery_error(exc) from exc

    @router.patch("/api/worktrees/{worktree_id}/pull-request/review-thread")
    def git_pull_request_review_thread_update(
        worktree_id: str,
        payload: WorktreePullRequestReviewThreadRequest,
    ) -> dict[str, Any]:
        try:
            return manager.update_pull_request_review_thread(
                worktree_id, expected_head_oid=payload.expected_head_oid,
                thread_id=payload.thread_id, resolved=payload.resolved,
                remote=payload.remote, head_remote=payload.head_remote,
            )
        except (KeyError, ValueError, WorktreeError, PermissionError) as exc:
            raise delivery_error(exc) from exc

    @router.patch("/api/worktrees/{worktree_id}/pull-request/file-viewed")
    def git_pull_request_file_viewed_update(
        worktree_id: str,
        payload: WorktreePullRequestFileViewedRequest,
    ) -> dict[str, Any]:
        try:
            return manager.update_pull_request_file_viewed(
                worktree_id, expected_head_oid=payload.expected_head_oid,
                path=payload.path, viewed=payload.viewed,
                remote=payload.remote, head_remote=payload.head_remote,
            )
        except (KeyError, ValueError, WorktreeError, PermissionError) as exc:
            raise delivery_error(exc) from exc

    @router.post("/api/worktrees/{worktree_id}/pull-request/merge-group/retry-failed")
    def git_pull_request_merge_group_retry_failed(
        worktree_id: str,
        payload: WorktreePullRequestMergeGroupRetryRequest,
    ) -> dict[str, Any]:
        try:
            return manager.retry_pull_request_merge_group_failed_jobs(
                worktree_id,
                expected_head_oid=payload.expected_head_oid,
                expected_merge_group_oid=payload.expected_merge_group_oid,
                workflow_run_id=payload.workflow_run_id,
                expected_run_attempt=payload.expected_run_attempt,
                remote=payload.remote,
                head_remote=payload.head_remote,
            )
        except (KeyError, ValueError, WorktreeError, PermissionError) as exc:
            raise delivery_error(exc) from exc

    @router.post("/api/pull-requests/managed/batch/status")
    def managed_pull_request_batch_status(
        payload: WorktreePullRequestBatchStatusRequest,
    ) -> dict[str, Any]:
        try:
            return manager.pull_request_batch_status(
                [item.model_dump() for item in payload.items]
            )
        except (KeyError, ValueError, WorktreeError) as exc:
            raise delivery_error(exc) from exc

    @router.patch("/api/pull-requests/managed/batch/collaboration")
    def managed_pull_request_batch_collaboration(
        payload: WorktreePullRequestBatchCollaborationRequest,
    ) -> dict[str, Any]:
        try:
            return manager.batch_update_pull_request_collaboration(
                [item.model_dump() for item in payload.items]
            )
        except (KeyError, ValueError, WorktreeError) as exc:
            raise delivery_error(exc) from exc

    @router.post("/api/pull-requests/managed/stack/plan")
    def managed_pull_request_stack_plan(
        payload: WorktreePullRequestStackPlanRequest,
    ) -> dict[str, Any]:
        try:
            return manager.pull_request_stack_plan(
                [item.model_dump() for item in payload.items]
            )
        except (KeyError, ValueError, WorktreeError, PermissionError) as exc:
            raise delivery_error(exc) from exc

    @router.post("/api/pull-requests/managed/stack/refresh")
    def managed_pull_request_stack_refresh(
        payload: WorktreePullRequestStackRefreshRequest,
    ) -> dict[str, Any]:
        try:
            return manager.refresh_pull_request_stack(
                [item.model_dump() for item in payload.items], method=payload.method
            )
        except (KeyError, ValueError, WorktreeError, PermissionError) as exc:
            raise delivery_error(exc) from exc

    @router.post("/api/worktrees/{worktree_id}/pull-request/queue")
    def git_pull_request_queue(
        worktree_id: str,
        payload: WorktreePullRequestQueueRequest,
    ) -> dict[str, Any]:
        try:
            return manager.enqueue_pull_request(
                worktree_id,
                expected_head_oid=payload.expected_head_oid,
                remote=payload.remote,
                head_remote=payload.head_remote,
                priority=payload.priority,
            )
        except (KeyError, ValueError, WorktreeError) as exc:
            raise delivery_error(exc) from exc

    @router.delete("/api/worktrees/{worktree_id}/pull-request/queue")
    def git_pull_request_dequeue(
        worktree_id: str,
        payload: WorktreePullRequestDequeueRequest,
    ) -> dict[str, Any]:
        try:
            return manager.dequeue_pull_request(
                worktree_id,
                expected_head_oid=payload.expected_head_oid,
                remote=payload.remote,
                head_remote=payload.head_remote,
            )
        except (KeyError, ValueError, WorktreeError) as exc:
            raise delivery_error(exc) from exc

    @router.delete("/api/worktrees/{worktree_id}")
    def remove_worktree(
        worktree_id: str,
        delete_branch: bool = False,
    ) -> dict[str, Any]:
        try:
            return manager.remove(worktree_id, delete_branch=delete_branch)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Worktree not found") from exc
        except WorktreeDirtyError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except WorktreeError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    return router

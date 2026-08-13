"""Managed Git worktrees with durable ownership and safe cleanup checks."""

from __future__ import annotations

import hashlib
import itertools
import json
import os
import re
import shutil
import sqlite3
import subprocess
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from threading import Lock
from typing import Any
from urllib.parse import quote
from uuid import uuid4


class WorktreeError(RuntimeError):
    """Base error for a failed or unsafe managed-worktree operation."""


class WorktreeDirtyError(WorktreeError):
    """Raised when cleanup would discard uncommitted work."""


class WorktreeManager:
    """Create and track task-owned worktrees under one exact managed root."""

    def __init__(
        self,
        root: str | Path,
        database: str | Path,
        *,
        allowed_project_roots: list[str | Path],
    ) -> None:
        self.root = Path(root).expanduser().resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.allowed_project_roots = [
            Path(item).expanduser().resolve() for item in allowed_project_roots
        ]
        self.database = Path(database)
        self.database.parent.mkdir(parents=True, exist_ok=True)
        self._lock = Lock()
        self._connection = sqlite3.connect(self.database, check_same_thread=False)
        self._connection.row_factory = sqlite3.Row
        with self._connection:
            self._connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS managed_worktrees (
                    worktree_id TEXT PRIMARY KEY,
                    owner_type TEXT NOT NULL,
                    owner_id TEXT NOT NULL,
                    execution_id TEXT NOT NULL UNIQUE,
                    repo_root TEXT NOT NULL,
                    worktree_path TEXT NOT NULL UNIQUE,
                    branch TEXT NOT NULL,
                    base_ref TEXT NOT NULL,
                    status TEXT NOT NULL,
                    error TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    removed_at TEXT
                );
                CREATE INDEX IF NOT EXISTS ix_worktrees_owner
                ON managed_worktrees(owner_type, owner_id, created_at DESC);
                CREATE TABLE IF NOT EXISTS worktree_actions (
                    action_id TEXT PRIMARY KEY,
                    worktree_id TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    arguments_json TEXT NOT NULL,
                    status TEXT NOT NULL,
                    result_json TEXT NOT NULL DEFAULT '{}',
                    error_type TEXT,
                    created_at TEXT NOT NULL,
                    finished_at TEXT,
                    FOREIGN KEY(worktree_id) REFERENCES managed_worktrees(worktree_id)
                );
                CREATE INDEX IF NOT EXISTS ix_worktree_actions
                ON worktree_actions(worktree_id, created_at DESC);
                """
            )
            self._connection.execute(
                "UPDATE worktree_actions SET status = 'interrupted', "
                "error_type = 'ProcessRestarted', finished_at = ? "
                "WHERE status = 'running'",
                (self._now(),),
            )

    @staticmethod
    def _now() -> str:
        return datetime.now(UTC).isoformat()

    def create(
        self,
        *,
        owner_type: str,
        owner_id: str,
        execution_id: str,
        project_path: str | Path,
        base_ref: str = "HEAD",
    ) -> dict[str, Any]:
        existing = self.for_execution(execution_id)
        if existing is not None:
            existing = self.get(existing["worktree_id"])
            if existing["status"] == "active":
                return existing
            raise WorktreeError(
                f"Execution {execution_id} already owns a {existing['status']} worktree"
            )
        project = Path(project_path).expanduser().resolve()
        if not any(project == root or root in project.parents for root in self.allowed_project_roots):
            raise PermissionError(f"Project is outside authorized roots: {project}")
        repo_root = Path(self._git(project, "rev-parse", "--show-toplevel")).resolve()
        if not any(repo_root == root or root in repo_root.parents for root in self.allowed_project_roots):
            raise PermissionError(f"Repository is outside authorized roots: {repo_root}")
        self._git(repo_root, "rev-parse", "--verify", base_ref)
        worktree_id = f"worktree_{uuid4().hex}"
        slug = re.sub(r"[^a-z0-9]+", "-", owner_id.casefold()).strip("-")[:40] or "task"
        suffix = uuid4().hex[:8]
        branch = f"bigbox/{owner_type}-{slug}-{suffix}"
        target = (self.root / repo_root.name / f"{slug}-{suffix}").resolve()
        if target == self.root or self.root not in target.parents:
            raise WorktreeError("Managed worktree target escapes its root")
        target.parent.mkdir(parents=True, exist_ok=True)
        now = self._now()
        with self._lock, self._connection:
            self._connection.execute(
                """
                INSERT INTO managed_worktrees (
                    worktree_id, owner_type, owner_id, execution_id, repo_root,
                    worktree_path, branch, base_ref, status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'creating', ?, ?)
                """,
                (
                    worktree_id, owner_type, owner_id, execution_id, str(repo_root),
                    str(target), branch, base_ref, now, now,
                ),
            )
        try:
            self._git(repo_root, "worktree", "add", "-b", branch, str(target), base_ref)
        except Exception as exc:
            with self._lock, self._connection:
                self._connection.execute(
                    "UPDATE managed_worktrees SET status = 'error', error = ?, updated_at = ? "
                    "WHERE worktree_id = ?",
                    (str(exc)[:2_000], self._now(), worktree_id),
                )
            raise
        with self._lock, self._connection:
            self._connection.execute(
                "UPDATE managed_worktrees SET status = 'active', updated_at = ? "
                "WHERE worktree_id = ?",
                (self._now(), worktree_id),
            )
        return self.get(worktree_id)

    def for_execution(self, execution_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT * FROM managed_worktrees WHERE execution_id = ?",
                (execution_id,),
            ).fetchone()
        return None if row is None else dict(row)

    def get(self, worktree_id: str) -> dict[str, Any]:
        with self._lock:
            row = self._connection.execute(
                "SELECT * FROM managed_worktrees WHERE worktree_id = ?",
                (worktree_id,),
            ).fetchone()
        if row is None:
            raise KeyError(worktree_id)
        value = dict(row)
        if value["status"] == "active":
            target = Path(value["worktree_path"])
            if not target.exists():
                now = self._now()
                error = "Managed worktree is missing from disk"
                with self._lock, self._connection:
                    self._connection.execute(
                        "UPDATE managed_worktrees SET status = 'missing', error = ?, "
                        "updated_at = ? WHERE worktree_id = ?",
                        (error, now, worktree_id),
                    )
                value.update(status="missing", error=error, updated_at=now)
                value["dirty"] = False
            else:
                value["dirty"] = bool(
                    self._git(target, "status", "--porcelain")
                )
        else:
            value["dirty"] = False
        return value

    def list(self, *, owner_id: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            if owner_id is None:
                rows = self._connection.execute(
                    "SELECT worktree_id FROM managed_worktrees ORDER BY created_at DESC"
                ).fetchall()
            else:
                rows = self._connection.execute(
                    "SELECT worktree_id FROM managed_worktrees WHERE owner_id = ? "
                    "ORDER BY created_at DESC",
                    (owner_id,),
                ).fetchall()
        return [self.get(row["worktree_id"]) for row in rows]

    def status(self, worktree_id: str) -> dict[str, Any]:
        record = self._active(worktree_id)
        target = Path(record["worktree_path"])
        raw = self._git(target, "status", "--porcelain=v1", "-z", "--untracked-files=all")
        parts = raw.split("\0") if raw else []
        files = []
        index = 0
        while index < len(parts):
            entry = parts[index]
            index += 1
            if not entry:
                continue
            code = entry[:2]
            path = entry[3:]
            original_path = None
            if any(marker in code for marker in ("R", "C")) and index < len(parts):
                original_path = parts[index]
                index += 1
            files.append(
                {
                    "path": path,
                    "original_path": original_path,
                    "index": code[0],
                    "worktree": code[1],
                }
            )
        branch = self._git(target, "branch", "--show-current")
        head = self._git(target, "rev-parse", "HEAD")
        upstream = self._try_git(target, "rev-parse", "--abbrev-ref", "@{upstream}")
        ahead = behind = 0
        if upstream:
            counts = self._git(
                target,
                "rev-list",
                "--left-right",
                "--count",
                "HEAD...@{upstream}",
            ).split()
            if len(counts) == 2:
                ahead, behind = (int(value) for value in counts)
        return {
            "worktree_id": worktree_id,
            "branch": branch,
            "head": head,
            "upstream": upstream or None,
            "ahead": ahead,
            "behind": behind,
            "dirty": bool(files),
            "files": files,
        }

    def diff(
        self,
        worktree_id: str,
        *,
        staged: bool = False,
        paths: list[str] | None = None,
        max_characters: int = 120_000,
    ) -> dict[str, Any]:
        record = self._active(worktree_id)
        if max_characters < 1_000 or max_characters > 200_000:
            raise ValueError("Diff max_characters must be between 1000 and 200000")
        target = Path(record["worktree_path"])
        normalized = self._paths(target, paths or []) if paths else []
        arguments = ["diff", "--no-ext-diff", "--no-color"]
        if staged:
            arguments.append("--cached")
        stat_arguments = [*arguments, "--stat"]
        if normalized:
            arguments.extend(["--", *normalized])
            stat_arguments.extend(["--", *normalized])
        patch = self._git(target, *arguments)
        stat = self._git(target, *stat_arguments)
        truncated = len(patch) > max_characters
        return {
            "worktree_id": worktree_id,
            "staged": staged,
            "paths": normalized,
            "stat": stat,
            "patch": patch[:max_characters],
            "truncated": truncated,
        }

    def stage(self, worktree_id: str, paths: list[str]) -> dict[str, Any]:
        record = self._active(worktree_id)
        target = Path(record["worktree_path"])
        normalized = self._paths(target, paths)
        return self._action(
            record,
            "stage",
            {"path_count": len(normalized)},
            lambda: self._stage_result(target, normalized),
        )

    def unstage(self, worktree_id: str, paths: list[str]) -> dict[str, Any]:
        record = self._active(worktree_id)
        target = Path(record["worktree_path"])
        normalized = self._paths(target, paths)
        return self._action(
            record,
            "unstage",
            {"path_count": len(normalized)},
            lambda: self._unstage_result(target, normalized),
        )

    def commit(self, worktree_id: str, message: str) -> dict[str, Any]:
        record = self._active(worktree_id)
        target = Path(record["worktree_path"])
        normalized = str(message).strip()
        if not normalized or len(normalized) > 4_000:
            raise ValueError("Commit message must contain 1-4000 characters")
        if not self._git(target, "diff", "--cached", "--name-only"):
            raise WorktreeError("No staged changes to commit")

        def operation() -> dict[str, Any]:
            previous = self._git(target, "rev-parse", "HEAD")
            self._git(target, "commit", "--no-gpg-sign", "-m", normalized)
            head = self._git(target, "rev-parse", "HEAD")
            return {"previous_head": previous, "head": head, "branch": record["branch"]}

        return self._action(
            record,
            "commit",
            {"message_characters": len(normalized)},
            operation,
        )

    def push(
        self,
        worktree_id: str,
        *,
        remote: str = "origin",
        set_upstream: bool = True,
    ) -> dict[str, Any]:
        record = self._active(worktree_id)
        if not re.fullmatch(r"[A-Za-z0-9._-]{1,100}", remote):
            raise ValueError("Invalid Git remote name")
        target = Path(record["worktree_path"])
        self._git(target, "remote", "get-url", remote)

        def operation() -> dict[str, Any]:
            arguments = ["push"]
            if set_upstream:
                arguments.append("--set-upstream")
            arguments.extend([remote, record["branch"]])
            self._git(target, *arguments)
            return {
                "remote": remote,
                "branch": record["branch"],
                "head": self._git(target, "rev-parse", "HEAD"),
            }

        return self._action(
            record,
            "push",
            {"remote": remote, "set_upstream": set_upstream},
            operation,
        )

    def create_pull_request(
        self,
        worktree_id: str,
        *,
        title: str,
        body: str = "",
        base: str = "main",
        remote: str = "origin",
        head_remote: str | None = None,
        draft: bool = False,
    ) -> dict[str, Any]:
        record = self._active(worktree_id)
        normalized_title = str(title).strip()
        if not normalized_title or len(normalized_title) > 250:
            raise ValueError("Pull request title must contain 1-250 characters")
        if len(body) > 20_000:
            raise ValueError("Pull request body cannot exceed 20000 characters")
        if not re.fullmatch(r"[A-Za-z0-9._/-]{1,200}", base) or base.startswith("-"):
            raise ValueError("Invalid pull request base branch")
        gh = shutil.which("gh")
        if gh is None:
            raise WorktreeError("GitHub CLI is not installed")
        target = Path(record["worktree_path"])
        remote_url = self._git(target, "remote", "get-url", remote)
        repository = self._github_repository(remote_url)
        if repository is None:
            raise WorktreeError("Pull requests require a GitHub remote")
        head_repository = (
            self._github_remote_repository(target, head_remote)
            if head_remote is not None
            else repository
        )
        head_selector = record["branch"]
        if head_repository.casefold() != repository.casefold():
            head_selector = f"{head_repository.split('/', 1)[0]}:{record['branch']}"

        def operation() -> dict[str, Any]:
            arguments = [
                "pr", "create", "--repo", repository, "--head", head_selector,
                "--base", base, "--title", normalized_title, "--body-file", "-",
            ]
            if draft:
                arguments.append("--draft")
            output = self._command(target, [gh, *arguments], stdin=body)
            url = next(
                (line.strip() for line in output.splitlines() if line.strip().startswith("https://")),
                "",
            )
            return {"url": url, "repository": repository, "draft": draft}

        return self._action(
            record,
            "pull_request",
            {
                "repository": repository,
                "base": base,
                "draft": draft,
                "title_characters": len(normalized_title),
                "body_characters": len(body),
                "head_remote": head_remote,
                "head_repository": head_repository,
            },
            operation,
        )

    def pull_request_status(
        self,
        worktree_id: str,
        *,
        remote: str = "origin",
        head_remote: str | None = None,
    ) -> dict[str, Any]:
        """Read the PR for the exact managed branch without persisting its content."""
        record, target, gh, repository = self._github_context(worktree_id, remote)
        pull_request = self._pull_request_status_from_context(
            record=record,
            target=target,
            gh=gh,
            repository=repository,
        )
        pull_request = self._bind_pull_request_head_remote(
            pull_request, target=target, head_remote=head_remote
        )
        review_details = self._pull_request_review_details(
            target=target,
            gh=gh,
            repository=repository,
            number=pull_request["number"],
        )
        merge_queue = self._merge_queue_entry(
            target=target,
            gh=gh,
            repository=repository,
            number=pull_request["number"],
        )
        return {
            **pull_request,
            **review_details,
            "merge_queue": merge_queue,
            "merge_group": self._merge_group_actions_status(
                target=target, gh=gh, repository=repository,
                number=pull_request["number"], merge_queue=merge_queue,
            ),
        }

    def retry_pull_request_merge_group_failed_jobs(
        self,
        worktree_id: str,
        *,
        expected_head_oid: str,
        expected_merge_group_oid: str,
        workflow_run_id: int,
        expected_run_attempt: int,
        remote: str = "origin",
        head_remote: str | None = None,
    ) -> dict[str, Any]:
        """Retry failed Actions jobs for the exact current merge group."""
        expected_head = self._expected_head_oid(expected_head_oid)
        expected_group = self._expected_head_oid(expected_merge_group_oid)
        if not isinstance(workflow_run_id, int) or workflow_run_id <= 0:
            raise ValueError("Workflow run ID must be a positive integer")
        if not isinstance(expected_run_attempt, int) or expected_run_attempt <= 0:
            raise ValueError("Workflow run attempt must be a positive integer")
        record, target, gh, repository = self._github_context(worktree_id, remote)
        current = self._pull_request_status_from_context(
            record=record, target=target, gh=gh, repository=repository
        )

        def operation() -> dict[str, Any]:
            reviewed = self._pull_request_status_from_context(
                record=record, target=target, gh=gh, repository=repository,
                selector=current["number"],
            )
            reviewed = self._bind_pull_request_head_remote(
                reviewed, target=target, head_remote=head_remote
            )
            self._validate_pr_identity(current, reviewed, action="merge-group retry")
            self._validate_pr_mutation(reviewed, expected_head_oid=expected_head)
            queue = self._merge_queue_entry(
                target=target, gh=gh, repository=repository,
                number=reviewed["number"],
            )
            if queue is None:
                raise WorktreeError("Pull request is no longer in the merge queue")
            if queue["head_oid"] != expected_head:
                raise WorktreeError("Merge queue entry no longer matches the reviewed head")
            group = self._merge_group_actions_status(
                target=target, gh=gh, repository=repository,
                number=reviewed["number"], merge_queue=queue,
            )
            if group["head_oid"] != expected_group:
                raise WorktreeError("Merge group changed after review")
            run = next(
                (item for item in group["runs"] if item["id"] == workflow_run_id),
                None,
            )
            if run is None:
                raise WorktreeError("Workflow run does not belong to the current merge group")
            if run["run_attempt"] != expected_run_attempt:
                raise WorktreeError("Workflow run attempt changed after review")
            if run["status"] != "completed" or run["conclusion"] != "failure":
                raise WorktreeError("Only a completed failed workflow run can be retried")
            self._command(
                target,
                [
                    gh, "api", "--method", "POST",
                    f"repos/{repository}/actions/runs/{workflow_run_id}/rerun-failed-jobs",
                ],
            )
            confirmed = self._workflow_run(
                target=target, gh=gh, repository=repository,
                workflow_run_id=workflow_run_id,
            )
            if (
                confirmed["event"] != "merge_group"
                or confirmed["head_sha"] != expected_group
                or reviewed["number"] not in confirmed["pull_request_numbers"]
                or confirmed["run_attempt"] < expected_run_attempt
            ):
                raise WorktreeError("GitHub returned an invalid workflow retry receipt")
            return self._pr_receipt(reviewed, changed=True) | {
                "accepted": True,
                "merge_group_oid": expected_group,
                "workflow_run_id": workflow_run_id,
                "previous_run_attempt": expected_run_attempt,
                "current_run_attempt": confirmed["run_attempt"],
                "status": confirmed["status"],
                "conclusion": confirmed["conclusion"],
            }

        return self._action(
            record,
            "pull_request_merge_group_failed_jobs_retry",
            {
                "repository": repository, "number": current["number"],
                "expected_head_oid": expected_head,
                "expected_merge_group_oid": expected_group,
                "workflow_run_id": workflow_run_id,
                "expected_run_attempt": expected_run_attempt,
                "head_remote": head_remote,
            },
            operation,
        )

    def update_pull_request_review_thread(
        self,
        worktree_id: str,
        *,
        expected_head_oid: str,
        thread_id: str,
        resolved: bool,
        remote: str = "origin",
        head_remote: str | None = None,
    ) -> dict[str, Any]:
        """Resolve or reopen one review thread belonging to the reviewed PR."""
        expected = self._expected_head_oid(expected_head_oid)
        node_id = self._node_id(thread_id, kind="review thread")
        record, target, gh, repository = self._github_context(worktree_id, remote)
        current = self._pull_request_status_from_context(
            record=record, target=target, gh=gh, repository=repository
        )

        def operation() -> dict[str, Any]:
            reviewed = self._pull_request_status_from_context(
                record=record, target=target, gh=gh, repository=repository,
                selector=current["number"],
            )
            reviewed = self._bind_pull_request_head_remote(
                reviewed, target=target, head_remote=head_remote
            )
            self._validate_pr_identity(current, reviewed, action="thread update")
            self._validate_pr_mutation(reviewed, expected_head_oid=expected)
            details = self._pull_request_review_details(
                target=target, gh=gh, repository=repository,
                number=reviewed["number"],
            )
            thread = next(
                (item for item in details["review_threads"] if item["id"] == node_id),
                None,
            )
            if thread is None:
                raise WorktreeError("Review thread does not belong to this pull request")
            if thread["resolved"] is resolved:
                return self._pr_receipt(reviewed, changed=False) | {
                    "thread_id": node_id, "resolved": resolved,
                }
            capability = "viewer_can_resolve" if resolved else "viewer_can_unresolve"
            if not thread[capability]:
                raise PermissionError("GitHub does not permit this review-thread change")
            self._mutate_review_thread(
                target=target, gh=gh, thread_id=node_id, resolved=resolved
            )
            confirmed = self._pull_request_review_details(
                target=target, gh=gh, repository=repository,
                number=reviewed["number"],
            )
            refreshed = next(
                (item for item in confirmed["review_threads"] if item["id"] == node_id),
                None,
            )
            if refreshed is None or refreshed["resolved"] is not resolved:
                raise WorktreeError("GitHub did not confirm the review-thread state")
            return self._pr_receipt(reviewed, changed=True) | {
                "thread_id": node_id, "resolved": resolved,
            }

        return self._action(
            record,
            "pull_request_review_thread_update",
            {
                "repository": repository, "number": current["number"],
                "thread_id": node_id, "resolved": resolved,
                "expected_head_oid": expected, "head_remote": head_remote,
            },
            operation,
        )

    def update_pull_request_file_viewed(
        self,
        worktree_id: str,
        *,
        expected_head_oid: str,
        path: str,
        viewed: bool,
        remote: str = "origin",
        head_remote: str | None = None,
    ) -> dict[str, Any]:
        """Set one changed file's viewer state after proving PR membership."""
        expected = self._expected_head_oid(expected_head_oid)
        normalized_path = self._pull_request_file_path(path)
        record, target, gh, repository = self._github_context(worktree_id, remote)
        current = self._pull_request_status_from_context(
            record=record, target=target, gh=gh, repository=repository
        )

        def operation() -> dict[str, Any]:
            reviewed = self._pull_request_status_from_context(
                record=record, target=target, gh=gh, repository=repository,
                selector=current["number"],
            )
            reviewed = self._bind_pull_request_head_remote(
                reviewed, target=target, head_remote=head_remote
            )
            self._validate_pr_identity(current, reviewed, action="file-view update")
            self._validate_pr_mutation(reviewed, expected_head_oid=expected)
            details = self._pull_request_review_details(
                target=target, gh=gh, repository=repository,
                number=reviewed["number"],
            )
            file_state = next(
                (item for item in details["files"] if item["path"] == normalized_path),
                None,
            )
            if file_state is None:
                raise WorktreeError("File does not belong to this pull request diff")
            if file_state["viewed"] is viewed:
                return self._pr_receipt(reviewed, changed=False) | {
                    "path_sha256": hashlib.sha256(normalized_path.encode()).hexdigest(),
                    "viewed": viewed,
                }
            self._mutate_file_viewed(
                target=target, gh=gh, pull_request_id=reviewed["node_id"],
                path=normalized_path, viewed=viewed,
            )
            confirmed = self._pull_request_review_details(
                target=target, gh=gh, repository=repository,
                number=reviewed["number"],
            )
            refreshed = next(
                (item for item in confirmed["files"] if item["path"] == normalized_path),
                None,
            )
            if refreshed is None or refreshed["viewed"] is not viewed:
                raise WorktreeError("GitHub did not confirm the file viewed state")
            return self._pr_receipt(reviewed, changed=True) | {
                "path_sha256": hashlib.sha256(normalized_path.encode()).hexdigest(),
                "viewed": viewed,
            }

        return self._action(
            record,
            "pull_request_file_viewed_update",
            {
                "repository": repository, "number": current["number"],
                "path_sha256": hashlib.sha256(normalized_path.encode()).hexdigest(),
                "viewed": viewed, "expected_head_oid": expected,
                "head_remote": head_remote,
            },
            operation,
        )

    def update_pull_request(
        self,
        worktree_id: str,
        *,
        title: str | None = None,
        body: str | None = None,
        base: str | None = None,
        remote: str = "origin",
        head_remote: str | None = None,
    ) -> dict[str, Any]:
        """Update bounded PR metadata while keeping body text out of audit and argv."""
        record, target, gh, repository = self._github_context(worktree_id, remote)
        normalized_title = str(title).strip() if title is not None else None
        if normalized_title is not None and not 1 <= len(normalized_title) <= 250:
            raise ValueError("Pull request title must contain 1-250 characters")
        if body is not None and len(body) > 20_000:
            raise ValueError("Pull request body cannot exceed 20000 characters")
        if base is not None and (
            not re.fullmatch(r"[A-Za-z0-9._/-]{1,200}", base) or base.startswith("-")
        ):
            raise ValueError("Invalid pull request base branch")
        fields = [
            name for name, value in (("title", title), ("body", body), ("base", base))
            if value is not None
        ]
        if not fields:
            raise ValueError("Provide at least one pull request field to update")
        current = self._pull_request_status_from_context(
            record=record, target=target, gh=gh, repository=repository
        )
        def operation() -> dict[str, Any]:
            reviewed = self._pull_request_status_from_context(
                record=record, target=target, gh=gh, repository=repository,
                selector=current["number"],
            )
            reviewed = self._bind_pull_request_head_remote(
                reviewed, target=target, head_remote=head_remote
            )
            if reviewed["number"] != current["number"]:
                raise WorktreeError("Pull request identity changed before update")
            self._validate_pr_mutation(reviewed)
            arguments = ["pr", "edit", str(reviewed["number"]), "--repo", repository]
            if normalized_title is not None:
                arguments.extend(["--title", normalized_title])
            if base is not None:
                arguments.extend(["--base", base])
            if body is not None:
                arguments.extend(["--body-file", "-"])
            self._command(target, [gh, *arguments], stdin=body if body is not None else None)
            refreshed = self._pull_request_status_from_context(
                record=record, target=target, gh=gh, repository=repository,
                selector=current["number"],
            )
            refreshed = self._bind_pull_request_head_remote(
                refreshed, target=target, head_remote=head_remote
            )
            return self._pr_receipt(refreshed, changed=True)

        return self._action(
            record,
            "pull_request_update",
            {
                "repository": repository,
                "number": current["number"],
                "fields": fields,
                "title_characters": len(normalized_title or ""),
                "body_characters": len(body or ""),
                "head_remote": head_remote,
            },
            operation,
        )

    def update_pull_request_collaboration(
        self,
        worktree_id: str,
        *,
        expected_head_oid: str,
        add_reviewers: list[str] | None = None,
        remove_reviewers: list[str] | None = None,
        add_labels: list[str] | None = None,
        remove_labels: list[str] | None = None,
        milestone: str | None = None,
        clear_milestone: bool = False,
        remote: str = "origin",
        head_remote: str | None = None,
    ) -> dict[str, Any]:
        """Update PR collaboration metadata with a reviewed-head and value-free audit."""
        if not re.fullmatch(r"[0-9a-fA-F]{40}", expected_head_oid):
            raise ValueError("Expected pull request head must be a full commit OID")
        expected = expected_head_oid.casefold()
        additions = self._reviewer_names(add_reviewers or [])
        removals = self._reviewer_names(remove_reviewers or [])
        label_additions = self._bounded_names(add_labels or [], kind="label")
        label_removals = self._bounded_names(remove_labels or [], kind="label")
        if set(map(str.casefold, additions)) & set(map(str.casefold, removals)):
            raise ValueError("A reviewer cannot be added and removed in one update")
        if set(map(str.casefold, label_additions)) & set(map(str.casefold, label_removals)):
            raise ValueError("A label cannot be added and removed in one update")
        normalized_milestone = None
        if milestone is not None:
            normalized_milestone = self._bounded_names([milestone], kind="milestone")[0]
        if normalized_milestone is not None and clear_milestone:
            raise ValueError("A milestone cannot be set and cleared in one update")
        fields = [
            name
            for name, present in (
                ("add_reviewers", bool(additions)),
                ("remove_reviewers", bool(removals)),
                ("add_labels", bool(label_additions)),
                ("remove_labels", bool(label_removals)),
                ("milestone", normalized_milestone is not None),
                ("clear_milestone", bool(clear_milestone)),
            )
            if present
        ]
        if not fields:
            raise ValueError("Provide at least one pull request collaboration change")
        record, target, gh, repository = self._github_context(worktree_id, remote)
        current = self._pull_request_status_from_context(
            record=record, target=target, gh=gh, repository=repository
        )

        def operation() -> dict[str, Any]:
            reviewed = self._pull_request_status_from_context(
                record=record, target=target, gh=gh, repository=repository,
                selector=current["number"],
            )
            reviewed = self._bind_pull_request_head_remote(
                reviewed, target=target, head_remote=head_remote
            )
            if reviewed["number"] != current["number"]:
                raise WorktreeError("Pull request identity changed before update")
            self._validate_pr_mutation(reviewed, expected_head_oid=expected)
            arguments = ["pr", "edit", str(reviewed["number"]), "--repo", repository]
            for value in additions:
                arguments.extend(["--add-reviewer", value])
            for value in removals:
                arguments.extend(["--remove-reviewer", value])
            for value in label_additions:
                arguments.extend(["--add-label", value])
            for value in label_removals:
                arguments.extend(["--remove-label", value])
            if normalized_milestone is not None:
                arguments.extend(["--milestone", normalized_milestone])
            if clear_milestone:
                arguments.append("--remove-milestone")
            self._command(target, [gh, *arguments])
            refreshed = self._pull_request_status_from_context(
                record=record, target=target, gh=gh, repository=repository,
                selector=current["number"],
            )
            refreshed = self._bind_pull_request_head_remote(
                refreshed, target=target, head_remote=head_remote
            )
            return self._pr_receipt(refreshed, changed=True) | {
                "review_request_count": len(refreshed["review_requests"]),
                "label_count": len(refreshed["labels"]),
                "milestone_set": refreshed["milestone"] is not None,
            }

        return self._action(
            record,
            "pull_request_collaboration_update",
            {
                "repository": repository,
                "number": current["number"],
                "fields": fields,
                "add_reviewer_count": len(additions),
                "remove_reviewer_count": len(removals),
                "add_label_count": len(label_additions),
                "remove_label_count": len(label_removals),
                "milestone_set": normalized_milestone is not None,
                "milestone_cleared": bool(clear_milestone),
                "expected_head_oid": expected,
                "head_remote": head_remote,
            },
            operation,
        )

    def merge_pull_request(
        self,
        worktree_id: str,
        *,
        expected_head_oid: str,
        method: str = "squash",
        delete_branch: bool = False,
        remote: str = "origin",
        head_remote: str | None = None,
    ) -> dict[str, Any]:
        """Merge only the reviewed head after rechecking reviews, checks, and mergeability."""
        if method not in {"merge", "squash", "rebase"}:
            raise ValueError("Pull request merge method must be merge, squash, or rebase")
        if not re.fullmatch(r"[0-9a-fA-F]{40}", expected_head_oid):
            raise ValueError("Expected pull request head must be a full commit OID")
        expected = expected_head_oid.casefold()
        record, target, gh, repository = self._github_context(worktree_id, remote)
        current = self._pull_request_status_from_context(
            record=record, target=target, gh=gh, repository=repository
        )
        if current["state"] == "MERGED":
            current = self._bind_pull_request_head_remote(
                current, target=target, head_remote=head_remote
            )
            return self._pr_receipt(current, changed=False)

        def operation() -> dict[str, Any]:
            reviewed = self._pull_request_status_from_context(
                record=record, target=target, gh=gh, repository=repository,
                selector=current["number"],
            )
            reviewed = self._bind_pull_request_head_remote(
                reviewed, target=target, head_remote=head_remote
            )
            self._validate_pr_mutation(reviewed)
            self._validate_merge(reviewed, expected)
            arguments = [
                "pr", "merge", str(reviewed["number"]), "--repo", repository,
                f"--{method}", "--match-head-commit", expected,
            ]
            if delete_branch:
                arguments.append("--delete-branch")
            self._command(target, [gh, *arguments])
            merged = self._pull_request_status_from_context(
                record=record, target=target, gh=gh, repository=repository,
                selector=current["number"],
            )
            merged = self._bind_pull_request_head_remote(
                merged, target=target, head_remote=head_remote
            )
            if merged["state"] != "MERGED":
                raise WorktreeError("GitHub did not confirm the pull request merge")
            return self._pr_receipt(merged, changed=True)

        return self._action(
            record,
            "pull_request_merge",
            {
                "repository": repository,
                "number": current["number"],
                "method": method,
                "delete_branch": bool(delete_branch),
                "expected_head_oid": expected,
                "head_remote": head_remote,
            },
            operation,
        )

    def enqueue_pull_request(
        self,
        worktree_id: str,
        *,
        expected_head_oid: str,
        remote: str = "origin",
        head_remote: str | None = None,
        priority: str = "normal",
    ) -> dict[str, Any]:
        """Request the repository-configured merge queue without a direct-merge fallback."""
        if not re.fullmatch(r"[0-9a-fA-F]{40}", expected_head_oid):
            raise ValueError("Expected pull request head must be a full commit OID")
        if priority not in {"normal", "front"}:
            raise ValueError("Merge queue priority must be normal or front")
        expected = expected_head_oid.casefold()
        jump = priority == "front"
        record, target, gh, repository = self._github_context(worktree_id, remote)
        current = self._pull_request_status_from_context(
            record=record, target=target, gh=gh, repository=repository
        )
        if current["state"] == "MERGED":
            current = self._bind_pull_request_head_remote(
                current, target=target, head_remote=head_remote
            )
            return self._pr_receipt(current, changed=False) | {"queue_requested": False}

        def operation() -> dict[str, Any]:
            reviewed = self._pull_request_status_from_context(
                record=record, target=target, gh=gh, repository=repository,
                selector=current["number"],
            )
            reviewed = self._bind_pull_request_head_remote(
                reviewed, target=target, head_remote=head_remote
            )
            if reviewed["number"] != current["number"]:
                raise WorktreeError("Pull request identity changed before queue request")
            self._validate_queue(reviewed, expected)
            queue_rule = self._merge_queue_rule(
                target=target, gh=gh, repository=repository, branch=reviewed["base"]
            )
            self._mutate_merge_queue(
                target=target,
                gh=gh,
                operation="enqueuePullRequest",
                node_id=reviewed["node_id"],
                expected_head_oid=expected,
                jump=jump,
            )
            refreshed = self._pull_request_status_from_context(
                record=record, target=target, gh=gh, repository=repository,
                selector=current["number"],
            )
            refreshed = self._bind_pull_request_head_remote(
                refreshed, target=target, head_remote=head_remote
            )
            queue_entry = None
            if refreshed["state"] != "MERGED":
                queue_entry = self._merge_queue_entry(
                    target=target,
                    gh=gh,
                    repository=repository,
                    number=refreshed["number"],
                )
            if refreshed["state"] != "MERGED" and queue_entry is None:
                raise WorktreeError("GitHub did not confirm a merge queue request")
            if (
                queue_entry is not None
                and queue_entry["head_oid"]
                and queue_entry["head_oid"] != expected
            ):
                raise WorktreeError("Merge queue entry head does not match the reviewed head")
            if queue_entry is not None and queue_entry["jump"] is not jump:
                raise WorktreeError("Merge queue priority does not match the requested priority")
            return self._pr_receipt(refreshed, changed=True) | {
                "queue_requested": refreshed["state"] != "MERGED",
                "queue_merge_method": queue_rule["merge_method"],
                "queue_priority": priority,
                "merge_queue": queue_entry,
            }

        return self._action(
            record,
            "pull_request_enqueue",
            {
                "repository": repository,
                "number": current["number"],
                "expected_head_oid": expected,
                "head_remote": head_remote,
                "priority": priority,
            },
            operation,
        )

    def update_pull_request_branch(
        self,
        worktree_id: str,
        *,
        expected_head_oid: str,
        method: str = "merge",
        remote: str = "origin",
        head_remote: str | None = None,
    ) -> dict[str, Any]:
        """Merge or rebase the base branch into the exact reviewed PR head."""
        if not re.fullmatch(r"[0-9a-fA-F]{40}", expected_head_oid):
            raise ValueError("Expected pull request head must be a full commit OID")
        if method not in {"merge", "rebase"}:
            raise ValueError("Pull request branch update method must be merge or rebase")
        expected = expected_head_oid.casefold()
        record, target, gh, repository = self._github_context(worktree_id, remote)
        current = self._pull_request_status_from_context(
            record=record, target=target, gh=gh, repository=repository
        )

        def operation() -> dict[str, Any]:
            reviewed = self._pull_request_status_from_context(
                record=record, target=target, gh=gh, repository=repository,
                selector=current["number"],
            )
            reviewed = self._bind_pull_request_head_remote(
                reviewed, target=target, head_remote=head_remote
            )
            if reviewed["number"] != current["number"]:
                raise WorktreeError("Pull request identity changed before branch update")
            self._validate_pr_mutation(reviewed, expected_head_oid=expected)
            if self._merge_queue_entry(
                target=target, gh=gh, repository=repository, number=reviewed["number"]
            ) is not None:
                raise WorktreeError("Remove the pull request from the merge queue before updating its branch")
            mutation_head = self._mutate_pull_request_branch(
                target=target,
                gh=gh,
                node_id=reviewed["node_id"],
                expected_head_oid=expected,
                method=method,
                number=reviewed["number"],
            )
            refreshed = self._pull_request_status_from_context(
                record=record, target=target, gh=gh, repository=repository,
                selector=current["number"],
            )
            refreshed = self._bind_pull_request_head_remote(
                refreshed, target=target, head_remote=head_remote
            )
            if refreshed["number"] != reviewed["number"]:
                raise WorktreeError("Pull request identity changed after branch update")
            if refreshed["head_oid"] != mutation_head:
                raise WorktreeError("GitHub branch update receipt does not match the pull request head")
            local_head = self._git(target, "rev-parse", "HEAD").casefold()
            if not re.fullmatch(r"[0-9a-f]{40}", local_head):
                raise WorktreeError("Managed worktree HEAD is invalid")
            return self._pr_receipt(
                refreshed, changed=refreshed["head_oid"] != expected
            ) | {
                "update_method": method,
                "previous_head_oid": expected,
                "local_head_oid": local_head,
                "local_head_stale": local_head != refreshed["head_oid"],
            }

        return self._action(
            record,
            "pull_request_branch_update",
            {
                "repository": repository,
                "number": current["number"],
                "expected_head_oid": expected,
                "method": method,
                "head_remote": head_remote,
            },
            operation,
        )

    def pull_request_batch_status(
        self, items: list[dict[str, Any]]
    ) -> dict[str, Any]:
        """Read a bounded set of managed pull requests with explicit per-item errors."""
        normalized = self._pull_request_batch_items(items)
        results: list[dict[str, Any]] = []
        for item in normalized:
            try:
                value = self.pull_request_status(
                    item["worktree_id"], remote=item["remote"],
                    head_remote=item["head_remote"],
                )
                results.append({
                    "worktree_id": item["worktree_id"], "status": "succeeded",
                    "remote": item["remote"], "head_remote": item["head_remote"],
                    "pull_request": value,
                })
            except (KeyError, ValueError, WorktreeError, PermissionError) as exc:
                results.append({
                    "worktree_id": item["worktree_id"], "status": "failed",
                    "remote": item["remote"], "head_remote": item["head_remote"],
                    "error": str(exc)[:500],
                })
        succeeded = sum(item["status"] == "succeeded" for item in results)
        return {
            "items": results, "count": len(results), "succeeded": succeeded,
            "failed": len(results) - succeeded,
        }

    def batch_update_pull_request_collaboration(
        self, items: list[dict[str, Any]]
    ) -> dict[str, Any]:
        """Apply independently audited collaboration changes to selected managed PRs."""
        normalized = self._pull_request_batch_items(items)
        results: list[dict[str, Any]] = []
        for item in normalized:
            try:
                value = self.update_pull_request_collaboration(
                    item["worktree_id"],
                    expected_head_oid=str(item.get("expected_head_oid") or ""),
                    add_reviewers=list(item.get("add_reviewers") or []),
                    remove_reviewers=list(item.get("remove_reviewers") or []),
                    add_labels=list(item.get("add_labels") or []),
                    remove_labels=list(item.get("remove_labels") or []),
                    milestone=item.get("milestone"),
                    clear_milestone=bool(item.get("clear_milestone")),
                    remote=item["remote"], head_remote=item["head_remote"],
                )
                results.append({
                    "worktree_id": item["worktree_id"], "status": "succeeded",
                    "pull_request": value,
                })
            except (KeyError, ValueError, WorktreeError, PermissionError) as exc:
                results.append({
                    "worktree_id": item["worktree_id"], "status": "failed",
                    "error": str(exc)[:500],
                })
        succeeded = sum(item["status"] == "succeeded" for item in results)
        return {
            "items": results, "count": len(results), "succeeded": succeeded,
            "failed": len(results) - succeeded,
        }

    def pull_request_stack_plan(self, items: list[dict[str, Any]]) -> dict[str, Any]:
        """Bind every native stack entry to exactly one managed worktree."""
        normalized = self._pull_request_batch_items(items)
        if len(normalized) > 20:
            raise ValueError("Pull request stacks support at most 20 managed entries")
        bound: list[dict[str, Any]] = []
        canonical_stack: dict[str, Any] | None = None
        seen_pull_requests: set[tuple[str, int]] = set()
        for item in normalized:
            record, target, gh, repository = self._github_context(
                item["worktree_id"], item["remote"]
            )
            status = self._pull_request_status_from_context(
                record=record, target=target, gh=gh, repository=repository
            )
            status = self._bind_pull_request_head_remote(
                status, target=target, head_remote=item["head_remote"]
            )
            if canonical_stack is None:
                canonical_stack = self._pull_request_native_stack(
                    target=target, gh=gh, repository=repository,
                    number=status["number"],
                )
                if canonical_stack is None:
                    raise WorktreeError(
                        "Every selected pull request must belong to a native GitHub stack"
                    )
            key = (status["repository"].casefold(), status["number"])
            if key in seen_pull_requests:
                raise WorktreeError("A pull request is bound to more than one managed worktree")
            seen_pull_requests.add(key)
            entry = next(
                (
                    value for value in canonical_stack["entries"]
                    if value["number"] == status["number"]
                ),
                None,
            )
            if (
                entry is None or entry["head_oid"] != status["head_oid"]
                or entry["head"] != status["head"] or entry["base"] != status["base"]
                or entry["head_repository"].casefold()
                != status["head_repository"].casefold()
            ):
                raise WorktreeError("Managed pull request does not match its native stack entry")
            if status["state"] != "OPEN":
                raise WorktreeError("Only an entirely open pull request stack can be refreshed")
            if status["cross_repository"] and not status["head_remote_bound"]:
                raise WorktreeError("Stacked fork pull requests require explicit head remote bindings")
            bound.append({
                "position": entry["position"], "worktree_id": item["worktree_id"],
                "remote": item["remote"], "head_remote": item["head_remote"],
                "repository": status["repository"], "number": status["number"],
                "title": status["title"], "head": status["head"],
                "head_oid": status["head_oid"], "base": status["base"],
                "merge_state": str(status.get("merge_state") or ""),
                "merge_queue": self._merge_queue_entry(
                    target=target, gh=gh, repository=repository,
                    number=status["number"],
                ),
            })
        assert canonical_stack is not None
        expected_keys = {
            (canonical_stack["repository"].casefold(), entry["number"])
            for entry in canonical_stack["entries"]
        }
        if seen_pull_requests != expected_keys or len(bound) != canonical_stack["size"]:
            raise WorktreeError("Bind every native stack entry before planning a refresh")
        bound.sort(key=lambda value: value["position"])
        if [value["position"] for value in bound] != list(range(1, len(bound) + 1)):
            raise WorktreeError("Managed stack bindings are not contiguous")
        return {
            "stack": {
                key: canonical_stack[key]
                for key in ("id", "number", "base", "size", "repository")
            },
            "entries": bound,
            "count": len(bound),
            "execution_order": "bottom_to_top",
        }

    def refresh_pull_request_stack(
        self, items: list[dict[str, Any]], *, method: str = "merge"
    ) -> dict[str, Any]:
        """Refresh a fully bound native stack bottom-to-top with stop-on-failure."""
        if method not in {"merge", "rebase"}:
            raise ValueError("Pull request stack update method must be merge or rebase")
        normalized = self._pull_request_batch_items(items)
        expected_by_worktree = {
            item["worktree_id"]: self._expected_head_oid(
                str(item.get("expected_head_oid") or "")
            )
            for item in normalized
        }
        plan = self.pull_request_stack_plan(normalized)
        for entry in plan["entries"]:
            if expected_by_worktree[entry["worktree_id"]] != entry["head_oid"]:
                raise WorktreeError("A stacked pull request head changed after preview")
            if entry["merge_queue"] is not None:
                raise WorktreeError("Remove every stacked pull request from its merge queue first")
        results: list[dict[str, Any]] = []
        failed_entry: dict[str, Any] | None = None
        for entry in plan["entries"]:
            if failed_entry is not None:
                results.append({
                    "position": entry["position"],
                    "worktree_id": entry["worktree_id"],
                    "number": entry["number"], "status": "blocked",
                    "blocked_by_position": failed_entry["position"],
                    "blocked_by_worktree_id": failed_entry["worktree_id"],
                })
                continue
            try:
                receipt = self.update_pull_request_branch(
                    entry["worktree_id"], expected_head_oid=entry["head_oid"],
                    method=method, remote=entry["remote"],
                    head_remote=entry["head_remote"],
                )
                results.append({
                    "position": entry["position"],
                    "worktree_id": entry["worktree_id"],
                    "number": entry["number"], "status": "succeeded",
                    "pull_request": receipt,
                })
            except (KeyError, ValueError, WorktreeError, PermissionError) as exc:
                failed_entry = entry
                results.append({
                    "position": entry["position"],
                    "worktree_id": entry["worktree_id"],
                    "number": entry["number"], "status": "failed",
                    "error": str(exc)[:500],
                })
        succeeded = sum(item["status"] == "succeeded" for item in results)
        failed = sum(item["status"] == "failed" for item in results)
        return {
            "stack": plan["stack"], "items": results, "count": len(results),
            "succeeded": succeeded, "failed": failed,
            "blocked": len(results) - succeeded - failed,
            "execution_order": "bottom_to_top", "method": method,
        }

    def pull_request_stack_conflict_preview(
        self, items: list[dict[str, Any]], *, method: str = "merge"
    ) -> dict[str, Any]:
        """Preview a fully bound native stack with authoritative local conflict detection.

        Zero writes to pull requests or user worktrees: refs are only fetched into
        isolated refs/bigbox/stack-preview/* namespaces and conflicts are decided by
        ``git merge-tree`` on the exact fetched base/head OIDs, never by GitHub's
        mergeable flag (which is only attached as auxiliary evidence).
        """
        if method not in {"merge", "rebase"}:
            raise ValueError("Pull request stack update method must be merge or rebase")
        normalized = self._pull_request_batch_items(items)
        expected_by_worktree = {
            item["worktree_id"]: self._expected_head_oid(
                str(item.get("expected_head_oid") or "")
            )
            for item in normalized
        }
        plan = self.pull_request_stack_plan(normalized)
        probed: list[tuple[dict[str, Any], Path, str, str]] = []
        for entry in plan["entries"]:
            if expected_by_worktree[entry["worktree_id"]] != entry["head_oid"]:
                raise WorktreeError("A stacked pull request head changed after preview")
            if entry["merge_queue"] is not None:
                raise WorktreeError("Remove every stacked pull request from its merge queue first")
            record = self._active(entry["worktree_id"])
            if record["dirty"]:
                raise WorktreeDirtyError("A stacked managed worktree has uncommitted changes")
            target = Path(record["worktree_path"])
            base_oid, head_oid = self._fetch_stack_entry_refs(
                target, entry,
                namespace=f"refs/bigbox/stack-preview/{entry['worktree_id']}",
            )
            if head_oid != entry["head_oid"]:
                raise WorktreeError("A stacked pull request head changed on its remote")
            probed.append((entry, target, base_oid, head_oid))
        entries: list[dict[str, Any]] = []
        blocked_by: int | None = None
        for entry, target, base_oid, head_oid in probed:
            row = {
                "position": entry["position"],
                "worktree_id": entry["worktree_id"],
                "number": entry["number"],
                "head": entry["head"],
                "head_oid": head_oid,
                "base": entry["base"],
                "base_oid": base_oid,
                "remote": entry["remote"],
                "head_remote": entry["head_remote"],
                "github_merge_state": entry.get("merge_state") or "",
                "planned_command": (
                    f"update_pull_request_branch(method={method}, "
                    f"expected_head_oid={head_oid})"
                ),
            }
            if blocked_by is not None:
                row.update(
                    status="blocked", auto_replay=False,
                    blocked_by_position=blocked_by,
                    conflicted_files=[], incoming_files=[],
                )
            else:
                conflicted = self._merge_tree_conflicts(
                    target, head_oid=head_oid, base_oid=base_oid
                )
                incoming = self._changed_files(
                    target, head_oid=head_oid, base_oid=base_oid
                )
                if conflicted:
                    blocked_by = entry["position"]
                    row.update(
                        status="conflicted", auto_replay=False,
                        conflicted_files=conflicted, incoming_files=incoming,
                    )
                else:
                    row.update(
                        status="clean", auto_replay=True,
                        conflicted_files=[], incoming_files=incoming,
                    )
            entries.append(row)
        clean = sum(row["status"] == "clean" for row in entries)
        conflicted = sum(row["status"] == "conflicted" for row in entries)
        return {
            "stack": plan["stack"], "method": method, "entries": entries,
            "count": len(entries), "clean": clean, "conflicted": conflicted,
            "blocked": len(entries) - clean - conflicted,
            "auto_replayable": [row["position"] for row in entries if row["auto_replay"]],
            "execution_order": "bottom_to_top", "writes": "none",
        }

    def _fetch_stack_entry_refs(
        self, target: Path, entry: dict[str, Any], *, namespace: str
    ) -> tuple[str, str]:
        """Fetch base and head into isolated refs and return their full OIDs."""
        for branch in (entry["base"], entry["head"]):
            if (
                not re.fullmatch(r"[A-Za-z0-9._/-]{1,200}", branch)
                or branch.startswith("-") or ".." in branch
            ):
                raise WorktreeError("Stack entry branch name is invalid")
        self._git(
            target, "fetch", "--no-tags", entry["remote"],
            f"+refs/heads/{entry['base']}:{namespace}/base",
        )
        head_remote = entry.get("head_remote") or entry["remote"]
        self._git(
            target, "fetch", "--no-tags", head_remote,
            f"+refs/heads/{entry['head']}:{namespace}/head",
        )
        base_oid = self._git(target, "rev-parse", f"{namespace}/base").casefold()
        head_oid = self._git(target, "rev-parse", f"{namespace}/head").casefold()
        if (
            not re.fullmatch(r"[0-9a-f]{40}", base_oid)
            or not re.fullmatch(r"[0-9a-f]{40}", head_oid)
        ):
            raise WorktreeError("Fetched stack refs did not resolve to full commit OIDs")
        return base_oid, head_oid

    @classmethod
    def _merge_tree_conflicts(
        cls, target: Path, *, head_oid: str, base_oid: str
    ) -> list[str]:
        """Return files that would conflict merging base into head (authoritative)."""
        return cls._merge_tree_result(target, head_oid=head_oid, base_oid=base_oid)[1]

    @classmethod
    def _merge_tree_result(
        cls, target: Path, *, head_oid: str, base_oid: str
    ) -> tuple[str, list[str]]:
        """Auto-merge base into head in-core; return (tree OID, conflicted files)."""
        completed = subprocess.run(
            [
                "git", "-C", str(target), "merge-tree", "--write-tree",
                "--name-only", head_oid, base_oid,
            ],
            capture_output=True, text=True, check=False, timeout=60,
            shell=False, env=cls._sanitized_environment(),
        )
        if completed.returncode not in (0, 1):
            output = f"{completed.stdout}{completed.stderr}".strip()
            raise WorktreeError(
                output[:2_000] or f"git merge-tree exited {completed.returncode}"
            )
        lines = completed.stdout.splitlines()
        if not lines or not re.fullmatch(r"[0-9a-f]{40}", lines[0].strip()):
            raise WorktreeError("git merge-tree returned an unexpected result")
        conflicts: list[str] = []
        for line in lines[1:]:
            if not line.strip():
                break
            conflicts.append(cls._pull_request_file_path(line))
        return lines[0].strip().casefold(), conflicts

    def _changed_files(
        self, target: Path, *, head_oid: str, base_oid: str
    ) -> list[str]:
        output = self._git(
            target, "diff", "--name-only", f"{head_oid}...{base_oid}"
        )
        names = [
            self._pull_request_file_path(line)
            for line in output.splitlines()
            if line.strip()
        ]
        if len(names) > 200:
            raise WorktreeError("Stack update touches more than 200 files")
        return names

    def open_pull_request_conflict_workspace(
        self,
        worktree_id: str,
        *,
        remote: str = "origin",
        head_remote: str | None = None,
        method: str = "merge",
    ) -> dict[str, Any]:
        """Materialize merge conflicts in an isolated managed worktree.

        The user's managed worktree is never touched; with ``method="merge"``
        the merge runs with diff3 markers inside a dedicated conflict worktree
        owned by this pull request, and with ``method="rebase"`` the head's
        commits are replayed onto the fetched base (also diff3), stopping at
        the first conflicted commit.
        """
        if method not in {"merge", "rebase"}:
            raise ValueError("Conflict workspace method must be merge or rebase")
        record, target, gh, repository = self._github_context(worktree_id, remote)
        if record["dirty"]:
            raise WorktreeDirtyError("Managed worktree has uncommitted changes")
        status = self._pull_request_status_from_context(
            record=record, target=target, gh=gh, repository=repository
        )
        status = self._bind_pull_request_head_remote(
            status, target=target, head_remote=head_remote
        )
        self._validate_pr_mutation(status)
        base_oid, head_oid = self._fetch_stack_entry_refs(
            target,
            {
                "worktree_id": worktree_id, "remote": remote,
                "head_remote": head_remote,
                "base": status["base"], "head": status["head"],
            },
            namespace=f"refs/bigbox/conflict/{worktree_id}",
        )
        if head_oid != status["head_oid"]:
            raise WorktreeError("Pull request head changed on its remote")
        conflict = self.create(
            owner_type="conflict-resolution",
            owner_id=worktree_id,
            execution_id=f"conflict-{worktree_id}",
            project_path=record["repo_root"],
            base_ref=head_oid,
        )
        workspace = Path(conflict["worktree_path"])
        if method == "rebase":
            if not self._rebase_in_progress(workspace):
                try:
                    self._git(
                        workspace, "-c", "merge.conflictStyle=diff3",
                        "rebase", base_oid,
                    )
                except WorktreeError:
                    if not self._git(workspace, "ls-files", "-u").strip():
                        raise
                else:
                    self._git(workspace, "reset", "--hard", head_oid)
                    raise WorktreeError(
                        "Base replays cleanly under the pull request head; "
                        "use the automatic stack refresh instead"
                    )
        elif not self._try_git(workspace, "rev-parse", "-q", "--verify", "MERGE_HEAD"):
            try:
                self._git(
                    workspace, "-c", "merge.conflictStyle=diff3",
                    "merge", "--no-ff", "--no-commit", base_oid,
                )
            except WorktreeError:
                if not self._git(workspace, "ls-files", "-u").strip():
                    raise
            else:
                self._try_git(workspace, "merge", "--abort")
                raise WorktreeError(
                    "Base merges cleanly into the pull request head; "
                    "use the automatic stack refresh instead"
                )
        files = self._conflicted_workspace_files(workspace)
        return {
            "worktree_id": worktree_id,
            "conflict_worktree_id": conflict["worktree_id"],
            "path": str(workspace),
            "repository": repository,
            "number": status["number"],
            "head": status["head"],
            "head_oid": head_oid,
            "base": status["base"],
            "base_oid": base_oid,
            "method": method,
            "conflicted_files": files,
            "next_steps": [
                "Edit each conflicted file inside the conflict worktree only",
                "git add the resolved files once no conflict markers remain",
                "Run the verification command, then resolve with explicit approval",
            ],
        }

    def _conflicted_workspace_files(self, workspace: Path) -> list[dict[str, Any]]:
        names = [
            name
            for name in self._git(
                workspace, "diff", "--name-only", "-z", "--diff-filter=U"
            ).split("\0")
            if name
        ][:100]
        files: list[dict[str, Any]] = []
        for name in names:
            path = self._pull_request_file_path(name)
            resolved = (workspace / Path(*PurePosixPath(path).parts)).resolve()
            if resolved != workspace and workspace not in resolved.parents:
                raise WorktreeError("Conflicted file escapes the conflict worktree")
            entry: dict[str, Any] = {"path": path, "hunks": [], "truncated": False}
            if resolved.is_file() and resolved.stat().st_size <= 2_000_000:
                entry["hunks"] = self._conflict_hunks(resolved)
            else:
                entry["truncated"] = True
            files.append(entry)
        return files

    @staticmethod
    def _conflict_hunks(path: Path) -> list[dict[str, Any]]:
        """Parse diff3 conflict markers into base/ours/theirs blocks."""
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        hunks: list[dict[str, Any]] = []
        index = 0
        while index < len(lines) and len(hunks) < 200:
            if not lines[index].startswith("<<<<<<<"):
                index += 1
                continue
            start_line = index + 1
            ours_label = lines[index][7:].strip()[:100]
            ours: list[str] = []
            base: list[str] | None = None
            theirs: list[str] = []
            section = "ours"
            theirs_label = ""
            closed = False
            index += 1
            while index < len(lines):
                current = lines[index]
                if current.startswith(">>>>>>>"):
                    theirs_label = current[7:].strip()[:100]
                    closed = True
                    index += 1
                    break
                if current.startswith("|||||||"):
                    base = []
                    section = "base"
                elif current == "=======":
                    section = "theirs"
                else:
                    target = {"ours": ours, "base": base, "theirs": theirs}[section]
                    if target is not None and len(target) < 500:
                        target.append(current[:1_000])
                index += 1
            hunks.append({
                "start_line": start_line,
                "ours_label": ours_label,
                "theirs_label": theirs_label,
                "ours": ours,
                "base": base,
                "theirs": theirs,
                "closed": closed,
            })
        return hunks

    def resolve_pull_request_conflict(
        self,
        worktree_id: str,
        *,
        conflict_worktree_id: str,
        expected_head_oid: str,
        remote: str = "origin",
        head_remote: str | None = None,
        method: str = "merge",
        test_command: list[str] | None = None,
        approved: bool = False,
        refresh_items: list[dict[str, Any]] | None = None,
        refresh_method: str = "merge",
    ) -> dict[str, Any]:
        """Verify a resolved conflict workspace and push only with explicit approval.

        Verification chain (fail closed on every step): no unmerged index entries,
        no leftover conflict markers, verification command passes, git status clean
        after the merge commit, commit lineage built on the exact reviewed head and
        fetched base, and the remote head has not drifted. With ``method="rebase"``
        the resolution must instead be a linear replay rooted on the exact fetched
        base (no merge commits, no rebase left in progress, and content confined to
        the reviewed head's changes plus the conflicted files). The merge push is
        never forced; the rebase push rewrites the branch and therefore uses
        ``--force-with-lease`` pinned to the just-verified remote head OID. Upper
        stack layers are refreshed bottom-to-top with stop-on-failure.
        """
        if method not in {"merge", "rebase"}:
            raise ValueError("Conflict resolution method must be merge or rebase")
        expected = self._expected_head_oid(expected_head_oid)
        record, target, gh, repository = self._github_context(worktree_id, remote)
        current = self._pull_request_status_from_context(
            record=record, target=target, gh=gh, repository=repository
        )

        def operation() -> dict[str, Any]:
            reviewed = self._pull_request_status_from_context(
                record=record, target=target, gh=gh, repository=repository,
                selector=current["number"],
            )
            reviewed = self._bind_pull_request_head_remote(
                reviewed, target=target, head_remote=head_remote
            )
            if reviewed["number"] != current["number"]:
                raise WorktreeError("Pull request identity changed before conflict resolution")
            self._validate_pr_mutation(reviewed, expected_head_oid=expected)
            conflict_record = self._active(conflict_worktree_id)
            if conflict_record["execution_id"] != f"conflict-{worktree_id}":
                raise WorktreeError("Conflict workspace does not belong to this pull request")
            workspace = Path(conflict_record["worktree_path"])
            if self._git(workspace, "ls-files", "-u").strip():
                raise WorktreeError("Conflicted files still have unmerged index entries")
            markers = self._leftover_conflict_markers(workspace)
            if markers:
                raise WorktreeError(f"Conflict markers remain: {', '.join(markers[:5])}")
            if method == "rebase" and self._rebase_in_progress(workspace):
                self._git(workspace, "-c", "core.editor=true", "rebase", "--continue")
                if self._rebase_in_progress(workspace):
                    raise WorktreeError(
                        "Rebase replay is still in progress; "
                        "resolve every conflicted commit first"
                    )
                if self._git(workspace, "ls-files", "-u").strip():
                    raise WorktreeError(
                        "Conflicted files still have unmerged index entries"
                    )
            argv = self._run_verification_command(
                workspace, test_command or ["git", "diff", "--check", "HEAD"]
            )
            if (
                method == "merge"
                and self._try_git(workspace, "rev-parse", "-q", "--verify", "MERGE_HEAD")
            ):
                self._git(workspace, "commit", "--no-edit")
            if self._git(workspace, "status", "--porcelain"):
                raise WorktreeError("Conflict worktree still has uncommitted changes")
            base_oid = self._git(
                workspace, "rev-parse", f"refs/bigbox/conflict/{worktree_id}/base"
            ).casefold()
            if method == "rebase":
                self._verify_rebase_replay(
                    workspace, target, base_oid=base_oid, expected=expected
                )
            else:
                first_parent = self._git(workspace, "rev-parse", "HEAD^1").casefold()
                second_parent = self._try_git(workspace, "rev-parse", "HEAD^2").casefold()
                if first_parent != expected or second_parent != base_oid:
                    raise WorktreeError(
                        "Resolved commit lineage is not a merge of the reviewed head and base"
                    )
            new_head = self._git(workspace, "rev-parse", "HEAD").casefold()
            push_remote = head_remote or remote
            remote_head = self._remote_head(
                target, push_remote, reviewed["head"]
            )
            if remote_head != expected:
                raise WorktreeError("Pull request head changed on its remote")
            receipt = {
                "repository": repository,
                "number": reviewed["number"],
                "head": reviewed["head"],
                "base": reviewed["base"],
                "base_oid": base_oid,
                "method": method,
                "previous_head_oid": expected,
                "new_head_oid": new_head,
                "verification_command": argv,
                "pushed": False,
                "approval_required": True,
            }
            if not approved:
                return receipt
            if method == "rebase":
                self._git(
                    workspace, "push",
                    f"--force-with-lease=refs/heads/{reviewed['head']}:{expected}",
                    push_remote, f"HEAD:refs/heads/{reviewed['head']}",
                )
            else:
                self._git(
                    workspace, "push", push_remote,
                    f"HEAD:refs/heads/{reviewed['head']}",
                )
            if self._remote_head(target, push_remote, reviewed["head"]) != new_head:
                raise WorktreeError("Remote did not confirm the resolved head")
            receipt["pushed"] = True
            receipt["approval_required"] = False
            if refresh_items:
                try:
                    receipt["stack_refresh"] = self.refresh_pull_request_stack(
                        refresh_items, method=refresh_method
                    )
                except (KeyError, ValueError, WorktreeError, PermissionError) as exc:
                    receipt["stack_refresh"] = {
                        "status": "failed", "error": str(exc)[:500],
                    }
            return receipt

        return self._action(
            record,
            "pull_request_conflict_resolve",
            {
                "repository": repository,
                "number": current["number"],
                "expected_head_oid": expected,
                "conflict_worktree_id": conflict_worktree_id,
                "method": method,
                "test_command": [str(value)[:200] for value in (test_command or [])],
                "approved": bool(approved),
                "head_remote": head_remote,
            },
            operation,
        )

    def _rebase_in_progress(self, workspace: Path) -> bool:
        """True while a rebase is actually running (REBASE_HEAD may linger)."""
        for state in ("rebase-merge", "rebase-apply"):
            path = Path(self._git(workspace, "rev-parse", "--git-path", state))
            if not path.is_absolute():
                path = (workspace / path).resolve()
            if path.is_dir():
                return True
        return False

    def _verify_rebase_replay(
        self, workspace: Path, target: Path, *, base_oid: str, expected: str
    ) -> None:
        """Fail closed unless HEAD is exactly the fetched base plus a linear replay.

        Invariants: every commit in ``base_oid..HEAD`` has exactly one parent and
        the chain is rooted on the exact fetched base OID (no merge commits, no
        unrelated root); the replay touches only files the reviewed head changed
        relative to its merge-base with base; and outside the files git itself
        reports as conflicted, the resolved tree is identical to git's own
        automatic merge of the reviewed head and base (so the reviewed head's
        changes are provably present and nothing unrelated was smuggled in).
        """
        if self._git(workspace, "rev-list", "--merges", f"{base_oid}..HEAD").strip():
            raise WorktreeError(
                "Rebase replay resolution must not introduce merge commits"
            )
        rows = [
            line.split()
            for line in self._git(
                workspace, "rev-list", "--parents", f"{base_oid}..HEAD"
            ).splitlines()
            if line.strip()
        ]
        if not rows:
            raise WorktreeError(
                "Rebase replay produced no commits on top of the fetched base"
            )
        if any(len(row) != 2 for row in rows) or rows[-1][1].casefold() != base_oid:
            raise WorktreeError(
                "Resolved commit lineage is not a linear replay on the fetched base"
            )
        for upper, lower in itertools.pairwise(rows):
            if upper[1] != lower[0]:
                raise WorktreeError(
                    "Resolved commit lineage is not a linear replay on the fetched base"
                )
        merge_base = self._git(
            workspace, "merge-base", expected, base_oid
        ).casefold()
        touched = {
            name
            for name in self._git(
                workspace, "diff", "--name-only", "-z", base_oid, "HEAD"
            ).split("\0")
            if name
        }
        head_changed = {
            name
            for name in self._git(
                workspace, "diff", "--name-only", "-z", merge_base, expected
            ).split("\0")
            if name
        }
        extra = sorted(touched - head_changed)
        if extra:
            raise WorktreeError(
                "Rebase replay touches files the reviewed head never changed: "
                + ", ".join(extra[:5])
            )
        auto_tree, conflicted = self._merge_tree_result(
            target, head_oid=expected, base_oid=base_oid
        )
        diverged = {
            name
            for name in self._git(
                workspace, "diff", "--name-only", "-z", auto_tree, "HEAD"
            ).split("\0")
            if name
        }
        outside = sorted(diverged - set(conflicted))
        if outside:
            raise WorktreeError(
                "Rebase replay diverges from the automatic replay result "
                "outside conflicted files: " + ", ".join(outside[:5])
            )

    def _remote_head(self, target: Path, remote: str, branch: str) -> str:
        if (
            not re.fullmatch(r"[A-Za-z0-9._/-]{1,200}", branch)
            or branch.startswith("-") or ".." in branch
        ):
            raise WorktreeError("Pull request head branch name is invalid")
        output = self._git(target, "ls-remote", remote, f"refs/heads/{branch}")
        if not output.strip():
            raise WorktreeError("Pull request head branch is missing on its remote")
        oid = output.split()[0].casefold()
        if not re.fullmatch(r"[0-9a-f]{40}", oid):
            raise WorktreeError("Remote returned an invalid head OID")
        return oid

    def _leftover_conflict_markers(self, workspace: Path) -> list[str]:
        marker = re.compile(r"^(<{7}|={7}|>{7})(\s|$)")
        names = [
            name
            for name in self._git(workspace, "ls-files", "-z").split("\0")
            if name
        ][:5_000]
        hits: list[str] = []
        for name in names:
            resolved = (workspace / Path(name)).resolve()
            if (
                (resolved != workspace and workspace not in resolved.parents)
                or not resolved.is_file()
                or resolved.stat().st_size > 2_000_000
            ):
                continue
            for number, line in enumerate(
                resolved.read_text(encoding="utf-8", errors="replace").splitlines(),
                start=1,
            ):
                if marker.match(line):
                    hits.append(f"{name}:{number}")
                    break
            if len(hits) >= 20:
                break
        return hits

    def _run_verification_command(
        self, workspace: Path, command: list[str]
    ) -> list[str]:
        if not isinstance(command, list) or not 1 <= len(command) <= 10:
            raise ValueError("Verification command must have 1-10 arguments")
        argv: list[str] = []
        for raw in command:
            value = str(raw)
            if not value or len(value) > 200 or any(ord(char) < 32 for char in value):
                raise ValueError("Invalid verification command argument")
            argv.append(value)
        completed = subprocess.run(
            argv, cwd=workspace, capture_output=True, text=True, check=False,
            timeout=300, shell=False, env=self._sanitized_environment(),
        )
        if completed.returncode != 0:
            output = f"{completed.stdout}{completed.stderr}".strip()
            raise WorktreeError(
                f"Verification command exited {completed.returncode}: {output[:500]}"
            )
        return argv

    def pull_request_check_recovery(
        self,
        worktree_id: str,
        *,
        remote: str = "origin",
        head_remote: str | None = None,
    ) -> dict[str, Any]:
        """Read-only recovery guidance for failing checks; never performs a rerun."""
        status = self.pull_request_status(
            worktree_id, remote=remote, head_remote=head_remote
        )
        items: list[dict[str, Any]] = []
        for check in status["checks"]:
            if check["passed"]:
                continue
            item = {
                "name": check["name"],
                "provider": check["provider"],
                "provider_basis": check["provider_basis"],
                "provider_name": check["provider_name"],
                "status": check["status"],
                "conclusion": check["conclusion"],
                "url": check["url"],
                "updated_at": check["updated_at"],
                "rerun_performed": False,
            }
            if check["provider"] == "github_actions":
                items.append(item | {
                    "rerun_available": True,
                    "action": "locked_actions_rerun",
                    "guidance": (
                        f"GitHub Actions check (identified by {check['provider_basis']}). "
                        "Re-run only through the locked Actions path that pins the "
                        "workflow run ID, run attempt, and head SHA, e.g. "
                        "retry_pull_request_merge_group_failed_jobs; never retrigger "
                        "without the SHA lock."
                    ),
                })
            elif check["provider"] == "third_party_check_run":
                items.append(item | {
                    "rerun_available": False,
                    "action": "manual_provider_rerun",
                    "guidance": (
                        f"Third-party check run from "
                        f"{check['provider_name'] or 'an external app'} (identified by "
                        f"{check['provider_basis']}). GitHub exposes no rerun API for "
                        "third-party check runs; open the details URL and re-run the "
                        "check in the provider UI, then re-read the pull request status."
                    ),
                })
            else:
                items.append(item | {
                    "rerun_available": False,
                    "action": "manual_status_context_refresh",
                    "guidance": (
                        f"Commit status context from "
                        f"{check['provider_name'] or 'an external service'} (identified "
                        f"by {check['provider_basis']}). Commit statuses have no rerun "
                        "API; ask the provider to re-deliver its webhook or push a new "
                        "commit to retrigger it."
                    ),
                })
        return {
            "repository": status["repository"],
            "number": status["number"],
            "head_oid": status["head_oid"],
            "items": items,
            "failing": len(items),
        }

    @staticmethod
    def _pull_request_batch_items(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if not 1 <= len(items) <= 20:
            raise ValueError("Provide between 1 and 20 pull request batch items")
        normalized: list[dict[str, Any]] = []
        seen: set[str] = set()
        for raw in items:
            if not isinstance(raw, dict):
                raise TypeError("Pull request batch items must be objects")
            worktree_id = str(raw.get("worktree_id") or "").strip()
            if not re.fullmatch(r"worktree_[0-9a-f]{32}", worktree_id):
                raise ValueError("Invalid managed worktree ID in pull request batch")
            if worktree_id in seen:
                raise ValueError("Pull request batch contains a duplicate worktree")
            seen.add(worktree_id)
            remote = str(raw.get("remote") or "origin")
            head_remote_raw = raw.get("head_remote")
            head_remote = str(head_remote_raw) if head_remote_raw is not None else None
            if not re.fullmatch(r"[A-Za-z0-9._-]{1,100}", remote):
                raise ValueError("Invalid base remote in pull request batch")
            if head_remote is not None and not re.fullmatch(
                r"[A-Za-z0-9._-]{1,100}", head_remote
            ):
                raise ValueError("Invalid head remote in pull request batch")
            normalized.append({**raw, "worktree_id": worktree_id,
                               "remote": remote, "head_remote": head_remote})
        return normalized

    def dequeue_pull_request(
        self,
        worktree_id: str,
        *,
        expected_head_oid: str,
        remote: str = "origin",
        head_remote: str | None = None,
    ) -> dict[str, Any]:
        """Remove the exact reviewed PR from GitHub's merge queue."""
        if not re.fullmatch(r"[0-9a-fA-F]{40}", expected_head_oid):
            raise ValueError("Expected pull request head must be a full commit OID")
        expected = expected_head_oid.casefold()
        record, target, gh, repository = self._github_context(worktree_id, remote)
        current = self._pull_request_status_from_context(
            record=record, target=target, gh=gh, repository=repository
        )

        def operation() -> dict[str, Any]:
            reviewed = self._pull_request_status_from_context(
                record=record, target=target, gh=gh, repository=repository,
                selector=current["number"],
            )
            reviewed = self._bind_pull_request_head_remote(
                reviewed, target=target, head_remote=head_remote
            )
            if reviewed["number"] != current["number"]:
                raise WorktreeError("Pull request identity changed before queue removal")
            self._validate_pr_mutation(reviewed, expected_head_oid=expected)
            queue_entry = self._merge_queue_entry(
                target=target, gh=gh, repository=repository, number=reviewed["number"]
            )
            if queue_entry is None:
                return self._pr_receipt(reviewed, changed=False) | {
                    "queue_removed": False,
                    "merge_queue": None,
                }
            if queue_entry["head_oid"] and queue_entry["head_oid"] != expected:
                raise WorktreeError("Merge queue entry head does not match the reviewed head")
            self._mutate_merge_queue(
                target=target,
                gh=gh,
                operation="dequeuePullRequest",
                node_id=reviewed["node_id"],
            )
            refreshed = self._pull_request_status_from_context(
                record=record, target=target, gh=gh, repository=repository,
                selector=current["number"],
            )
            refreshed = self._bind_pull_request_head_remote(
                refreshed, target=target, head_remote=head_remote
            )
            remaining = self._merge_queue_entry(
                target=target, gh=gh, repository=repository, number=refreshed["number"]
            )
            if remaining is not None:
                raise WorktreeError("GitHub did not confirm removal from the merge queue")
            return self._pr_receipt(refreshed, changed=True) | {
                "queue_removed": True,
                "merge_queue": None,
            }

        return self._action(
            record,
            "pull_request_dequeue",
            {
                "repository": repository,
                "number": current["number"],
                "expected_head_oid": expected,
                "head_remote": head_remote,
            },
            operation,
        )

    def _github_context(
        self, worktree_id: str, remote: str
    ) -> tuple[dict[str, Any], Path, str, str]:
        record = self._active(worktree_id)
        if not re.fullmatch(r"[A-Za-z0-9._-]{1,100}", remote):
            raise ValueError("Invalid Git remote name")
        gh = shutil.which("gh")
        if gh is None:
            raise WorktreeError("GitHub CLI is not installed")
        target = Path(record["worktree_path"])
        repository = self._github_repository(self._git(target, "remote", "get-url", remote))
        if repository is None:
            raise WorktreeError("Pull requests require a GitHub remote")
        return record, target, gh, repository

    def _bind_pull_request_head_remote(
        self,
        pull_request: dict[str, Any],
        *,
        target: Path,
        head_remote: str | None,
    ) -> dict[str, Any]:
        bound_repository = None
        if head_remote is not None:
            bound_repository = self._github_remote_repository(target, head_remote)
            if bound_repository.casefold() != pull_request["head_repository"].casefold():
                raise WorktreeError("Git head remote does not match the pull request head repository")
        bound = not pull_request["cross_repository"] or bound_repository is not None
        return {
            **pull_request,
            "head_remote": head_remote,
            "head_remote_bound": bound,
        }

    def _github_remote_repository(self, target: Path, remote: str) -> str:
        if not re.fullmatch(r"[A-Za-z0-9._-]{1,100}", remote):
            raise ValueError("Invalid Git remote name")
        repository = self._github_repository(self._git(target, "remote", "get-url", remote))
        if repository is None:
            raise WorktreeError("Pull request remotes must use GitHub")
        return repository

    def _pull_request_status_from_context(
        self,
        *,
        record: dict[str, Any],
        target: Path,
        gh: str,
        repository: str,
        selector: str | int | None = None,
    ) -> dict[str, Any]:
        fields = (
            "id,number,url,title,state,isDraft,mergeStateStatus,reviewDecision,"
            "headRefName,headRefOid,baseRefName,updatedAt,mergedAt,reviews,comments,"
            "statusCheckRollup,reviewRequests,labels,milestone,headRepository,"
            "headRepositoryOwner,isCrossRepository,maintainerCanModify,autoMergeRequest"
        )
        output = self._command(
            target,
            [
                gh, "pr", "view", str(selector or record["branch"]),
                "--repo", repository, "--json", fields,
            ],
        )
        try:
            raw = json.loads(output)
        except (TypeError, ValueError) as exc:
            raise WorktreeError("GitHub CLI returned invalid pull request JSON") from exc
        if not isinstance(raw, dict):
            raise WorktreeError("GitHub CLI returned invalid pull request JSON")
        number = int(raw.get("number") or 0)
        if number < 1:
            raise WorktreeError("GitHub CLI returned an invalid pull request number")
        return self._public_pull_request(raw, repository, record["branch"], [])

    def _pull_request_review_details(
        self,
        *,
        target: Path,
        gh: str,
        repository: str,
        number: int,
    ) -> dict[str, Any]:
        """Read bounded, paginated review state and the native stack."""
        owner, name = repository.split("/", 1)
        threads: list[dict[str, Any]] = []
        files: list[dict[str, Any]] = []
        stack: dict[str, Any] | None = None
        thread_cursor: str | None = None
        file_cursor: str | None = None
        threads_done = False
        files_done = False
        first = True
        while first or not threads_done or not files_done:
            query = (
                "query($owner:String!,$name:String!,$number:Int!,"
                "$threadsAfter:String,$filesAfter:String,$threadFirst:Int!,$fileFirst:Int!){"
                "repository(owner:$owner,name:$name){pullRequest(number:$number){"
                "id reviewThreads(first:$threadFirst,after:$threadsAfter){nodes{"
                "id isResolved isOutdated path line startLine subjectType "
                "viewerCanReply viewerCanResolve viewerCanUnresolve resolvedBy{login} "
                "comments(first:100){nodes{id body author{login} createdAt updatedAt "
                "replyTo{id}} pageInfo{hasNextPage endCursor}}}"
                "pageInfo{hasNextPage endCursor}}"
                "files(first:$fileFirst,after:$filesAfter){nodes{path additions deletions "
                "changeType viewerViewedState}pageInfo{hasNextPage endCursor}}"
                "stack{id number baseRefName size entries(first:100){nodes{id position "
                "pullRequest{id number url title state headRefName headRefOid baseRefName "
                "headRepository{nameWithOwner}}}pageInfo{hasNextPage endCursor}}}"
                "stackEntry{id position}}}}}"
            )
            variables = [
                "-F", f"owner={owner}", "-F", f"name={name}",
                "-F", f"number={number}",
                "-F", f"threadFirst={1 if threads_done else 50}",
                "-F", f"fileFirst={1 if files_done else 100}",
            ]
            if thread_cursor is not None:
                variables.extend(["-f", f"threadsAfter={thread_cursor}"])
            if file_cursor is not None:
                variables.extend(["-f", f"filesAfter={file_cursor}"])
            payload = self._graphql(target, gh, query, variables, kind="pull request review")
            repository_data = self._graphql_repository(payload, kind="pull request review")
            pull_request = repository_data.get("pullRequest")
            if not isinstance(pull_request, dict):
                raise WorktreeError("GitHub returned invalid pull request review JSON")
            if first:
                stack = self._public_pull_request_stack(
                    pull_request.get("stack"), pull_request.get("stackEntry"), repository
                )
            thread_connection = pull_request.get("reviewThreads")
            file_connection = pull_request.get("files")
            if not isinstance(thread_connection, dict) or not isinstance(file_connection, dict):
                raise WorktreeError("GitHub returned invalid pull request review JSON")
            if not threads_done and len(threads) < 200:
                threads.extend(
                    self._public_review_thread(item)
                    for item in list(thread_connection.get("nodes") or [])
                    if isinstance(item, dict)
                )
            if not files_done and len(files) < 1_000:
                files.extend(
                    self._public_pull_request_file(item)
                    for item in list(file_connection.get("nodes") or [])
                    if isinstance(item, dict)
                )
            if not threads_done:
                thread_cursor = self._next_graphql_cursor(
                    thread_connection, current_count=len(threads), limit=200,
                    kind="review thread",
                )
                threads_done = thread_cursor is None
            if not files_done:
                file_cursor = self._next_graphql_cursor(
                    file_connection, current_count=len(files), limit=1_000,
                    kind="pull request file",
                )
                files_done = file_cursor is None
            first = False
        for thread in threads:
            cursor = thread.pop("_comments_cursor", None)
            if cursor is not None:
                thread["comments"].extend(
                    self._review_thread_comment_pages(
                        target=target, gh=gh, thread_id=thread["id"],
                        cursor=cursor, current_count=len(thread["comments"]),
                    )
                )
            thread["comments_truncated"] = False
        return {"review_threads": threads, "files": files, "stack": stack}

    def _pull_request_native_stack(
        self,
        *,
        target: Path,
        gh: str,
        repository: str,
        number: int,
    ) -> dict[str, Any] | None:
        """Read a stack once without downloading review threads or changed files."""
        owner, name = repository.split("/", 1)
        query = (
            "query($owner:String!,$name:String!,$number:Int!){"
            "repository(owner:$owner,name:$name){pullRequest(number:$number){"
            "stack{id number baseRefName size entries(first:100){nodes{id position "
            "pullRequest{id number url title state headRefName headRefOid baseRefName "
            "headRepository{nameWithOwner}}}pageInfo{hasNextPage endCursor}}}"
            "stackEntry{id position}}}}}"
        )
        payload = self._graphql(
            target, gh, query,
            [
                "-F", f"owner={owner}", "-F", f"name={name}",
                "-F", f"number={number}",
            ],
            kind="pull request stack",
        )
        repository_data = self._graphql_repository(payload, kind="pull request stack")
        pull_request = repository_data.get("pullRequest")
        if not isinstance(pull_request, dict):
            raise WorktreeError("GitHub returned invalid pull request stack JSON")
        return self._public_pull_request_stack(
            pull_request.get("stack"), pull_request.get("stackEntry"), repository
        )

    @classmethod
    def _public_review_thread(cls, raw: dict[str, Any]) -> dict[str, Any]:
        node_id = cls._node_id(raw.get("id"), kind="review thread")
        comments_connection = raw.get("comments")
        if not isinstance(comments_connection, dict):
            raise WorktreeError("GitHub returned invalid review-thread comments")
        page_info = comments_connection.get("pageInfo")
        comments_truncated = bool(
            isinstance(page_info, dict) and page_info.get("hasNextPage") is True
        )
        comments_cursor = (
            str(page_info.get("endCursor") or "")
            if comments_truncated and isinstance(page_info, dict) else None
        )
        if comments_truncated and (
            not comments_cursor or len(comments_cursor) > 500
            or any(ord(char) < 32 for char in comments_cursor)
        ):
            raise WorktreeError("GitHub returned an invalid review-comment cursor")
        comments = []
        for item in list(comments_connection.get("nodes") or [])[:100]:
            if not isinstance(item, dict):
                continue
            comments.append(cls._public_review_comment(item))
        resolved_by = raw.get("resolvedBy")
        return {
            "id": node_id,
            "resolved": bool(raw.get("isResolved")),
            "outdated": bool(raw.get("isOutdated")),
            "path": str(raw.get("path") or "")[:1_000],
            "line": raw.get("line"), "start_line": raw.get("startLine"),
            "subject_type": str(raw.get("subjectType") or "")[:50],
            "viewer_can_reply": bool(raw.get("viewerCanReply")),
            "viewer_can_resolve": bool(raw.get("viewerCanResolve")),
            "viewer_can_unresolve": bool(raw.get("viewerCanUnresolve")),
            "resolved_by": str((resolved_by or {}).get("login") or "")[:100]
            if isinstance(resolved_by, dict) else "",
            "comments": comments,
            "_comments_cursor": comments_cursor,
        }

    @classmethod
    def _public_review_comment(cls, item: dict[str, Any]) -> dict[str, Any]:
        reply = item.get("replyTo")
        return {
            "id": cls._node_id(item.get("id"), kind="review comment"),
            "author": str((item.get("author") or {}).get("login") or "")[:100]
            if isinstance(item.get("author"), dict) else "",
            "body": str(item.get("body") or "")[:4_000],
            "created_at": item.get("createdAt"),
            "updated_at": item.get("updatedAt"),
            "reply_to_id": str((reply or {}).get("id") or "")[:200]
            if isinstance(reply, dict) else None,
        }

    def _review_thread_comment_pages(
        self,
        *,
        target: Path,
        gh: str,
        thread_id: str,
        cursor: str,
        current_count: int,
    ) -> list[dict[str, Any]]:
        comments: list[dict[str, Any]] = []
        next_cursor: str | None = cursor
        while next_cursor is not None:
            query = (
                "query($id:ID!,$after:String){node(id:$id){"
                "... on PullRequestReviewThread{comments(first:100,after:$after){"
                "nodes{id body author{login} createdAt updatedAt replyTo{id}}"
                "pageInfo{hasNextPage endCursor}}}}}"
            )
            payload = self._graphql(
                target, gh, query,
                ["-f", f"id={thread_id}", "-f", f"after={next_cursor}"],
                kind="review-thread comments",
            )
            node = payload["data"].get("node")
            connection = node.get("comments") if isinstance(node, dict) else None
            if not isinstance(connection, dict):
                raise WorktreeError("GitHub returned invalid review-thread comments JSON")
            comments.extend(
                self._public_review_comment(item)
                for item in list(connection.get("nodes") or [])
                if isinstance(item, dict)
            )
            next_cursor = self._next_graphql_cursor(
                connection, current_count=current_count + len(comments), limit=500,
                kind="review-thread comment",
            )
        return comments

    @staticmethod
    def _public_pull_request_file(raw: dict[str, Any]) -> dict[str, Any]:
        path = WorktreeManager._pull_request_file_path(raw.get("path"))
        state = str(raw.get("viewerViewedState") or "").upper()
        if state not in {"DISMISSED", "UNVIEWED", "VIEWED"}:
            raise WorktreeError("GitHub returned an invalid file viewed state")
        change_type = str(raw.get("changeType") or "").upper()
        if change_type not in {
            "ADDED", "CHANGED", "COPIED", "DELETED", "MODIFIED", "RENAMED",
        }:
            raise WorktreeError("GitHub returned an invalid pull request file change type")
        additions = raw.get("additions")
        deletions = raw.get("deletions")
        if not isinstance(additions, int) or additions < 0 or not isinstance(deletions, int) or deletions < 0:
            raise WorktreeError("GitHub returned invalid pull request file counts")
        return {
            "path": path, "additions": additions, "deletions": deletions,
            "change_type": change_type, "viewed_state": state,
            "viewed": state == "VIEWED",
        }

    @classmethod
    def _public_pull_request_stack(
        cls, raw: Any, current_entry: Any, repository: str
    ) -> dict[str, Any] | None:
        if raw is None:
            if current_entry is not None:
                raise WorktreeError("GitHub returned inconsistent pull request stack JSON")
            return None
        if not isinstance(raw, dict) or not isinstance(current_entry, dict):
            raise WorktreeError("GitHub returned invalid pull request stack JSON")
        stack_id = cls._node_id(raw.get("id"), kind="pull request stack")
        number = raw.get("number")
        size = raw.get("size")
        position = current_entry.get("position")
        if not all(isinstance(value, int) and value > 0 for value in (number, size, position)):
            raise WorktreeError("GitHub returned invalid pull request stack positions")
        if position > size or size > 100:
            raise WorktreeError("GitHub returned an invalid pull request stack size")
        base = str(raw.get("baseRefName") or "")
        if not re.fullmatch(r"[A-Za-z0-9._/-]{1,200}", base) or base.startswith("-"):
            raise WorktreeError("GitHub returned an invalid pull request stack base")
        entries_connection = raw.get("entries")
        if not isinstance(entries_connection, dict):
            raise WorktreeError("GitHub returned invalid pull request stack entries")
        page_info = entries_connection.get("pageInfo")
        if isinstance(page_info, dict) and page_info.get("hasNextPage") is True:
            raise WorktreeError("Pull request stack exceeds the supported 100 entries")
        entries = []
        for item in list(entries_connection.get("nodes") or []):
            if not isinstance(item, dict) or not isinstance(item.get("pullRequest"), dict):
                raise WorktreeError("GitHub returned an empty pull request stack entry")
            pr = item["pullRequest"]
            head_repository = pr.get("headRepository")
            head_repository_name = (
                str(head_repository.get("nameWithOwner") or "")
                if isinstance(head_repository, dict) else ""
            )
            head_oid = str(pr.get("headRefOid") or "").casefold()
            entry_position = item.get("position")
            pr_number = pr.get("number")
            pr_url = str(pr.get("url") or "")
            state = str(pr.get("state") or "").upper()
            if not isinstance(entry_position, int) or entry_position < 1:
                raise WorktreeError("GitHub returned an invalid stack entry position")
            if not isinstance(pr_number, int) or pr_number < 1:
                raise WorktreeError("GitHub returned an invalid stack pull request number")
            if not pr_url.startswith(f"https://github.com/{repository}/pull/"):
                raise WorktreeError("GitHub returned an invalid stack pull request URL")
            if state not in {"OPEN", "CLOSED", "MERGED"}:
                raise WorktreeError("GitHub returned an invalid stack pull request state")
            if not re.fullmatch(
                r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", head_repository_name
            ):
                raise WorktreeError("GitHub returned an invalid stack head repository")
            if not re.fullmatch(r"[0-9a-f]{40}", head_oid):
                raise WorktreeError("GitHub returned an invalid stack entry head")
            entries.append({
                "id": cls._node_id(item.get("id"), kind="pull request stack entry"),
                "position": entry_position, "number": pr_number,
                "url": pr_url[:500],
                "title": str(pr.get("title") or "")[:250],
                "state": state,
                "head": str(pr.get("headRefName") or "")[:200],
                "head_oid": head_oid, "base": str(pr.get("baseRefName") or "")[:200],
                "head_repository": head_repository_name,
            })
        entries.sort(key=lambda item: item["position"])
        if (
            len(entries) != size
            or [item["position"] for item in entries] != list(range(1, size + 1))
            or len({item["number"] for item in entries}) != size
        ):
            raise WorktreeError("GitHub returned an incomplete pull request stack")
        return {
            "id": stack_id, "number": number,
            "base": base,
            "size": size, "current_position": position,
            "repository": repository, "entries": entries,
        }

    @classmethod
    def _public_pull_request(
        cls,
        raw: dict[str, Any],
        repository: str,
        branch: str,
        inline_comments: list[dict[str, Any]],
    ) -> dict[str, Any]:
        if str(raw.get("headRefName") or "") != branch:
            raise WorktreeError("GitHub pull request does not match the managed branch")
        checks = [cls._public_check(item) for item in list(raw.get("statusCheckRollup") or [])]
        checks = [item for item in checks if item is not None][:100]
        reviews = [
            {
                "author": str((item.get("author") or {}).get("login") or "")[:100],
                "state": str(item.get("state") or "")[:50],
                "submitted_at": item.get("submittedAt"),
                "body": str(item.get("body") or "")[:4_000],
            }
            for item in list(raw.get("reviews") or [])[:100]
            if isinstance(item, dict)
        ]
        comments = [
            {
                "author": str((item.get("author") or {}).get("login") or "")[:100],
                "created_at": item.get("createdAt"),
                "updated_at": item.get("updatedAt"),
                "body": str(item.get("body") or "")[:4_000],
            }
            for item in list(raw.get("comments") or [])[:100]
            if isinstance(item, dict)
        ]
        review_threads = [
            {
                "id": int(item.get("id") or 0),
                "author": str((item.get("user") or {}).get("login") or "")[:100],
                "path": str(item.get("path") or "")[:1_000],
                "line": item.get("line") or item.get("original_line"),
                "side": str(item.get("side") or "")[:20],
                "created_at": item.get("created_at"),
                "updated_at": item.get("updated_at"),
                "body": str(item.get("body") or "")[:4_000],
                "in_reply_to_id": item.get("in_reply_to_id"),
            }
            for item in inline_comments[:200]
        ]
        expected_url = f"https://github.com/{repository}/pull/"
        url = str(raw.get("url") or "")
        if not url.startswith(expected_url):
            raise WorktreeError("GitHub pull request URL does not match its repository")
        head_oid = str(raw.get("headRefOid") or "").casefold()
        if not re.fullmatch(r"[0-9a-f]{40}", head_oid):
            raise WorktreeError("GitHub pull request head is invalid")
        node_id = str(raw.get("id") or "")
        if not re.fullmatch(r"[A-Za-z0-9_=-]{1,200}", node_id):
            raise WorktreeError("GitHub pull request node ID is invalid")
        head_repository = cls._head_repository(raw)
        cross_repository = head_repository.casefold() != repository.casefold()
        if bool(raw.get("isCrossRepository")) != cross_repository:
            raise WorktreeError("GitHub returned inconsistent fork identity")
        review_requests = [
            value
            for value in (cls._review_request_name(item) for item in list(raw.get("reviewRequests") or [])[:100])
            if value
        ]
        labels = [
            str(item.get("name") or "")[:100]
            for item in list(raw.get("labels") or [])[:100]
            if isinstance(item, dict) and str(item.get("name") or "").strip()
        ]
        milestone_raw = raw.get("milestone")
        milestone = (
            str(milestone_raw.get("title") or "")[:200]
            if isinstance(milestone_raw, dict) and milestone_raw.get("title")
            else None
        )
        auto_merge_raw = raw.get("autoMergeRequest")
        auto_merge_requested = isinstance(auto_merge_raw, dict)
        auto_merge_method = (
            str(auto_merge_raw.get("mergeMethod") or "").upper()
            if auto_merge_requested
            else ""
        )
        return {
            "repository": repository,
            "node_id": node_id,
            "number": int(raw.get("number") or 0),
            "url": url[:500],
            "title": str(raw.get("title") or "")[:250],
            "state": str(raw.get("state") or "").upper(),
            "draft": bool(raw.get("isDraft")),
            "merge_state": str(raw.get("mergeStateStatus") or "").upper(),
            "review_decision": str(raw.get("reviewDecision") or "").upper(),
            "head": str(raw.get("headRefName") or ""),
            "head_oid": head_oid,
            "head_repository": head_repository,
            "cross_repository": cross_repository,
            "maintainer_can_modify": bool(raw.get("maintainerCanModify")),
            "base": str(raw.get("baseRefName") or ""),
            "updated_at": raw.get("updatedAt"),
            "merged_at": raw.get("mergedAt"),
            "checks": checks,
            "checks_passed": all(item["passed"] for item in checks),
            "reviews": reviews,
            "comments": comments,
            "review_threads": review_threads,
            "review_requests": review_requests,
            "labels": labels,
            "milestone": milestone,
            "auto_merge_requested": auto_merge_requested,
            "auto_merge_method": auto_merge_method,
        }

    @staticmethod
    def _head_repository(raw: dict[str, Any]) -> str:
        value = raw.get("headRepository")
        name = ""
        if isinstance(value, dict):
            name = str(value.get("nameWithOwner") or "")
            if not name and value.get("name"):
                owner = raw.get("headRepositoryOwner")
                owner_name = str((owner or {}).get("login") or "") if isinstance(owner, dict) else ""
                if owner_name:
                    name = f"{owner_name}/{value['name']}"
        if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", name):
            raise WorktreeError("GitHub pull request head repository is invalid")
        return name

    @staticmethod
    def _review_request_name(item: Any) -> str:
        if not isinstance(item, dict):
            return ""
        login = str(item.get("login") or "")
        if login:
            return login[:100]
        slug = str(item.get("slug") or "")
        organization = item.get("organization")
        owner = str((organization or {}).get("login") or "") if isinstance(organization, dict) else ""
        return f"{owner}/{slug}"[:100] if owner and slug else slug[:100]

    @classmethod
    def _reviewer_names(cls, values: list[str]) -> list[str]:
        result = cls._bounded_names(values, kind="reviewer")
        pattern = re.compile(
            r"(?:@copilot|[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})"
            r"(?:/[A-Za-z0-9](?:[A-Za-z0-9-]{0,99}))?)"
        )
        if any(pattern.fullmatch(value) is None for value in result):
            raise ValueError("Invalid GitHub reviewer login or team")
        return result

    @staticmethod
    def _bounded_names(values: list[str], *, kind: str) -> list[str]:
        if len(values) > 50:
            raise ValueError(f"Provide at most 50 {kind} values")
        result: list[str] = []
        seen: set[str] = set()
        for raw in values:
            value = str(raw).strip()
            if not value or len(value) > 200 or any(ord(char) < 32 for char in value):
                raise ValueError(f"Invalid pull request {kind}")
            key = value.casefold()
            if key not in seen:
                seen.add(key)
                result.append(value)
        return result

    @staticmethod
    def _public_check(item: Any) -> dict[str, Any] | None:
        if not isinstance(item, dict):
            return None
        if "conclusion" in item or "status" in item:
            status = str(item.get("status") or "").upper()
            conclusion = str(item.get("conclusion") or "").upper()
            passed = status == "COMPLETED" and conclusion in {"SUCCESS", "NEUTRAL", "SKIPPED"}
            url = str(item.get("detailsUrl") or "")[:500]
            workflow = str(item.get("workflowName") or "")[:200]
            if workflow:
                provider, basis = "github_actions", "workflow_name"
            elif "/actions/runs/" in url:
                provider, basis = "github_actions", "details_url"
            else:
                provider, basis = "third_party_check_run", "check_run_without_actions_markers"
            updated_at = item.get("completedAt") or item.get("startedAt")
            return {
                "name": str(item.get("name") or "")[:200],
                "status": status,
                "conclusion": conclusion,
                "passed": passed,
                "url": url,
                "provider": provider,
                "provider_basis": basis,
                "provider_name": workflow or str(item.get("name") or "")[:200],
                "updated_at": updated_at,
            }
        state = str(item.get("state") or "").upper()
        context = str(item.get("context") or "")[:200]
        provider_name = context.split("/", 1)[0] if "/" in context else context
        return {
            "name": context,
            "status": state,
            "conclusion": state,
            "passed": state == "SUCCESS",
            "url": str(item.get("targetUrl") or "")[:500],
            "provider": "third_party_status_context",
            "provider_basis": "commit_status_context",
            "provider_name": provider_name,
            "updated_at": item.get("createdAt") or item.get("startedAt"),
        }

    @staticmethod
    def _validate_merge(pr: dict[str, Any], expected_head_oid: str) -> None:
        if pr["state"] != "OPEN":
            raise WorktreeError("Only an open pull request can be merged")
        if pr["draft"]:
            raise WorktreeError("Draft pull requests cannot be merged")
        if pr["head_oid"] != expected_head_oid:
            raise WorktreeError("Pull request head changed after review")
        if pr["review_decision"] in {"CHANGES_REQUESTED", "REVIEW_REQUIRED"}:
            raise WorktreeError("Pull request reviews do not permit merging")
        if pr["merge_state"] != "CLEAN":
            raise WorktreeError("Pull request is not in a clean merge state")
        if not pr["checks_passed"]:
            raise WorktreeError("Pull request checks are incomplete or failing")

    @classmethod
    def _validate_queue(cls, pr: dict[str, Any], expected_head_oid: str) -> None:
        cls._validate_pr_mutation(pr, expected_head_oid=expected_head_oid)
        if pr["draft"]:
            raise WorktreeError("Draft pull requests cannot enter the merge queue")
        if pr["review_decision"] in {"CHANGES_REQUESTED", "REVIEW_REQUIRED"}:
            raise WorktreeError("Pull request reviews do not permit merge queue entry")

    def _merge_queue_rule(
        self,
        *,
        target: Path,
        gh: str,
        repository: str,
        branch: str,
    ) -> dict[str, Any]:
        if not branch or len(branch) > 200:
            raise WorktreeError("Pull request base branch is invalid")
        output = self._command(
            target,
            [gh, "api", f"repos/{repository}/rules/branches/{quote(branch, safe='')}"]
        )
        try:
            rules = json.loads(output)
        except (TypeError, ValueError) as exc:
            raise WorktreeError("GitHub CLI returned invalid repository rules JSON") from exc
        if not isinstance(rules, list):
            raise WorktreeError("GitHub CLI returned invalid repository rules JSON")
        queue_rule = next(
            (
                item for item in rules
                if isinstance(item, dict) and item.get("type") == "merge_queue"
            ),
            None,
        )
        if queue_rule is None:
            raise WorktreeError("The pull request base branch does not require a merge queue")
        parameters = queue_rule.get("parameters")
        method = str((parameters or {}).get("merge_method") or "").upper()
        if not isinstance(parameters, dict) or method not in {"MERGE", "SQUASH", "REBASE"}:
            raise WorktreeError("GitHub returned an invalid merge queue rule")
        return {"merge_method": method}

    def _graphql(
        self,
        target: Path,
        gh: str,
        query: str,
        variables: list[str],
        *,
        kind: str,
    ) -> dict[str, Any]:
        output = self._command(
            target, [gh, "api", "graphql", "-f", f"query={query}", *variables]
        )
        try:
            payload = json.loads(output)
        except (TypeError, ValueError) as exc:
            raise WorktreeError(f"GitHub CLI returned invalid {kind} JSON") from exc
        if not isinstance(payload, dict) or not isinstance(payload.get("data"), dict):
            raise WorktreeError(f"GitHub CLI returned invalid {kind} JSON")
        return payload

    @staticmethod
    def _graphql_repository(payload: dict[str, Any], *, kind: str) -> dict[str, Any]:
        data = payload.get("data")
        repository = data.get("repository") if isinstance(data, dict) else None
        if not isinstance(repository, dict):
            raise WorktreeError(f"GitHub returned invalid {kind} repository JSON")
        return repository

    @staticmethod
    def _next_graphql_cursor(
        connection: dict[str, Any], *, current_count: int, limit: int, kind: str
    ) -> str | None:
        page_info = connection.get("pageInfo")
        if not isinstance(page_info, dict) or not isinstance(page_info.get("hasNextPage"), bool):
            raise WorktreeError(f"GitHub returned invalid {kind} pagination JSON")
        if not page_info["hasNextPage"]:
            return None
        if current_count >= limit:
            raise WorktreeError(f"GitHub {kind} count exceeds the supported limit of {limit}")
        cursor = str(page_info.get("endCursor") or "")
        if not cursor or len(cursor) > 500 or any(ord(char) < 32 for char in cursor):
            raise WorktreeError(f"GitHub returned an invalid {kind} pagination cursor")
        return cursor

    @staticmethod
    def _expected_head_oid(value: str) -> str:
        if not re.fullmatch(r"[0-9a-fA-F]{40}", str(value)):
            raise ValueError("Expected pull request head must be a full commit OID")
        return str(value).casefold()

    @staticmethod
    def _node_id(value: Any, *, kind: str) -> str:
        node_id = str(value or "")
        if not re.fullmatch(r"[A-Za-z0-9_=-]{1,200}", node_id):
            raise WorktreeError(f"GitHub returned an invalid {kind} node ID")
        return node_id

    @staticmethod
    def _pull_request_file_path(value: Any) -> str:
        raw = str(value or "").replace("\\", "/").strip()
        path = PurePosixPath(raw)
        if (
            not raw or len(raw) > 1_000 or path.is_absolute() or ".." in path.parts
            or ".git" in path.parts or raw.startswith("-")
            or any(ord(char) < 32 for char in raw)
        ):
            raise ValueError("Invalid pull request file path")
        return path.as_posix()

    @staticmethod
    def _validate_pr_identity(
        before: dict[str, Any], after: dict[str, Any], *, action: str
    ) -> None:
        if before["repository"].casefold() != after["repository"].casefold() or before["number"] != after["number"]:
            raise WorktreeError(f"Pull request identity changed before {action}")

    def _mutate_review_thread(
        self, *, target: Path, gh: str, thread_id: str, resolved: bool
    ) -> None:
        operation = "resolveReviewThread" if resolved else "unresolveReviewThread"
        query = (
            f"mutation($id:ID!){{{operation}(input:{{threadId:$id}}){{"
            "thread{id isResolved}}}}"
        )
        payload = self._graphql(
            target, gh, query, ["-f", f"id={thread_id}"], kind="review-thread mutation"
        )
        data = payload["data"]
        result = data.get(operation)
        thread = result.get("thread") if isinstance(result, dict) else None
        if (
            not isinstance(thread, dict) or thread.get("id") != thread_id
            or thread.get("isResolved") is not resolved
        ):
            raise WorktreeError("GitHub did not confirm the review-thread mutation")

    def _mutate_file_viewed(
        self,
        *,
        target: Path,
        gh: str,
        pull_request_id: str,
        path: str,
        viewed: bool,
    ) -> None:
        operation = "markFileAsViewed" if viewed else "unmarkFileAsViewed"
        query = (
            f"mutation($id:ID!,$path:String!){{{operation}(input:{{"
            "pullRequestId:$id,path:$path}){pullRequest{id}}}}"
        )
        payload = self._graphql(
            target, gh, query,
            ["-f", f"id={pull_request_id}", "-f", f"path={path}"],
            kind="file-view mutation",
        )
        data = payload["data"]
        result = data.get(operation)
        pull_request = result.get("pullRequest") if isinstance(result, dict) else None
        if not isinstance(pull_request, dict) or pull_request.get("id") != pull_request_id:
            raise WorktreeError("GitHub did not confirm the file viewed mutation")

    def _merge_queue_entry(
        self,
        *,
        target: Path,
        gh: str,
        repository: str,
        number: int,
    ) -> dict[str, Any] | None:
        owner, name = repository.split("/", 1)
        query = (
            "query($owner:String!,$name:String!,$number:Int!){"
            "repository(owner:$owner,name:$name){pullRequest(number:$number){"
            "mergeQueueEntry{state position enqueuedAt estimatedTimeToMerge "
            "jump solo headCommit{oid}}}}}"
        )
        output = self._command(
            target,
            [
                gh, "api", "graphql", "-f", f"query={query}",
                "-F", f"owner={owner}", "-F", f"name={name}",
                "-F", f"number={number}",
            ],
        )
        try:
            payload = json.loads(output)
        except (TypeError, ValueError) as exc:
            raise WorktreeError("GitHub CLI returned invalid merge queue JSON") from exc
        if not isinstance(payload, dict):
            raise WorktreeError("GitHub CLI returned invalid merge queue JSON")
        data = payload.get("data")
        repository_data = data.get("repository") if isinstance(data, dict) else None
        pull_request = (
            repository_data.get("pullRequest")
            if isinstance(repository_data, dict)
            else None
        )
        if not isinstance(pull_request, dict):
            raise WorktreeError("GitHub CLI returned invalid merge queue JSON")
        entry = pull_request.get("mergeQueueEntry")
        if entry is None:
            return None
        if not isinstance(entry, dict):
            raise WorktreeError("GitHub CLI returned invalid merge queue JSON")
        state = str(entry.get("state") or "").upper()
        if state not in {"AWAITING_CHECKS", "LOCKED", "MERGEABLE", "QUEUED", "UNMERGEABLE"}:
            raise WorktreeError("GitHub returned an invalid merge queue state")
        position = entry.get("position")
        if not isinstance(position, int) or position < 0:
            raise WorktreeError("GitHub returned an invalid merge queue position")
        head = entry.get("headCommit")
        head_oid = str((head or {}).get("oid") or "").casefold() if isinstance(head, dict) else ""
        if head_oid and not re.fullmatch(r"[0-9a-f]{40}", head_oid):
            raise WorktreeError("GitHub returned an invalid merge queue head")
        estimated = entry.get("estimatedTimeToMerge")
        jump = entry.get("jump")
        solo = entry.get("solo")
        if not isinstance(jump, bool) or not isinstance(solo, bool):
            raise WorktreeError("GitHub returned invalid merge queue priority JSON")
        return {
            "state": state,
            "position": position,
            "enqueued_at": entry.get("enqueuedAt"),
            "estimated_seconds": estimated if isinstance(estimated, int) else None,
            "head_oid": head_oid,
            "jump": jump,
            "solo": solo,
        }

    def _merge_group_actions_status(
        self,
        *,
        target: Path,
        gh: str,
        repository: str,
        number: int,
        merge_queue: dict[str, Any] | None,
    ) -> dict[str, Any] | None:
        """Find the current synthetic merge commit through official Actions runs."""
        if merge_queue is None:
            return None
        enqueued_at = self._github_timestamp(
            merge_queue.get("enqueued_at"), kind="merge queue enqueue"
        )
        matching: list[dict[str, Any]] = []
        for page in range(1, 11):
            output = self._command(
                target,
                [
                    gh, "api", "--method", "GET",
                    f"repos/{repository}/actions/runs",
                    "-f", "event=merge_group", "-f", "exclude_pull_requests=false",
                    "-f", f"created=>={merge_queue['enqueued_at']}",
                    "-F", "per_page=100", "-F", f"page={page}",
                ],
            )
            try:
                payload = json.loads(output)
            except (TypeError, ValueError) as exc:
                raise WorktreeError("GitHub CLI returned invalid merge group runs JSON") from exc
            runs = payload.get("workflow_runs") if isinstance(payload, dict) else None
            if not isinstance(runs, list):
                raise WorktreeError("GitHub CLI returned invalid merge group runs JSON")
            for raw in runs:
                if not isinstance(raw, dict):
                    raise WorktreeError("GitHub returned an invalid merge group run")
                pull_numbers = self._workflow_run_pull_request_numbers(raw)
                if number not in pull_numbers:
                    continue
                run = self._project_workflow_run(raw, repository=repository)
                if run["event"] != "merge_group":
                    raise WorktreeError("GitHub returned a non-merge-group workflow run")
                if self._github_timestamp(run["created_at"], kind="workflow run") < enqueued_at:
                    continue
                matching.append(run)
            if len(runs) < 100:
                break
        else:
            raise WorktreeError("GitHub merge group run count exceeds the supported limit")

        if not matching:
            return {
                "state": "NOT_FOUND", "head_oid": "", "head_branch": "",
                "created_at": None, "runs": [], "runs_truncated": False,
                "reason": "No merge_group workflow run is associated with this queue entry yet",
            }
        newest = max(matching, key=lambda item: (item["created_at"], item["id"]))
        head_oid = newest["head_sha"]
        group_runs = sorted(
            (item for item in matching if item["head_sha"] == head_oid),
            key=lambda item: (item["name"].casefold(), item["id"]),
        )
        if len(group_runs) > 50:
            raise WorktreeError("GitHub merge group workflow count exceeds the supported limit")
        for run in group_runs:
            run["failed_jobs"] = (
                self._workflow_run_failed_jobs(
                    target=target, gh=gh, repository=repository,
                    workflow_run_id=run["id"], expected_head_oid=head_oid,
                )
                if run["status"] == "completed" and run["conclusion"] == "failure"
                else []
            )
            run["retryable"] = (
                run["status"] == "completed" and run["conclusion"] == "failure"
            )
        if any(item["retryable"] for item in group_runs):
            state = "FAILED"
        elif any(item["status"] != "completed" for item in group_runs):
            state = "RUNNING"
        elif all(item["conclusion"] in {"success", "neutral", "skipped"} for item in group_runs):
            state = "PASSED"
        else:
            state = "BLOCKED"
        return {
            "state": state, "head_oid": head_oid,
            "head_branch": newest["head_branch"],
            "created_at": newest["created_at"], "runs": group_runs,
            "runs_truncated": False, "reason": None,
        }

    def _workflow_run_failed_jobs(
        self,
        *,
        target: Path,
        gh: str,
        repository: str,
        workflow_run_id: int,
        expected_head_oid: str,
    ) -> list[dict[str, Any]]:
        output = self._command(
            target,
            [
                gh, "api", "--method", "GET",
                f"repos/{repository}/actions/runs/{workflow_run_id}/jobs",
                "-f", "filter=latest", "-F", "per_page=100",
            ],
        )
        try:
            payload = json.loads(output)
        except (TypeError, ValueError) as exc:
            raise WorktreeError("GitHub CLI returned invalid workflow jobs JSON") from exc
        jobs = payload.get("jobs") if isinstance(payload, dict) else None
        total = payload.get("total_count") if isinstance(payload, dict) else None
        if not isinstance(jobs, list) or not isinstance(total, int) or total < 0:
            raise WorktreeError("GitHub CLI returned invalid workflow jobs JSON")
        if total > 100:
            raise WorktreeError("GitHub workflow job count exceeds the supported limit of 100")
        failed: list[dict[str, Any]] = []
        for raw in jobs:
            if not isinstance(raw, dict):
                raise WorktreeError("GitHub returned an invalid workflow job")
            if str(raw.get("conclusion") or "").casefold() != "failure":
                continue
            job_id = raw.get("id")
            run_id = raw.get("run_id")
            name = str(raw.get("name") or "")
            head_sha = str(raw.get("head_sha") or "").casefold()
            status = str(raw.get("status") or "").casefold()
            url = str(raw.get("html_url") or "")
            if (
                not isinstance(job_id, int) or job_id <= 0
                or run_id != workflow_run_id or not name or len(name) > 500
                or head_sha != expected_head_oid or status != "completed"
                or len(url) > 2_000 or any(ord(char) < 32 for char in url)
            ):
                raise WorktreeError("GitHub returned an invalid failed workflow job")
            failed.append(
                {"id": job_id, "name": name, "status": status,
                 "conclusion": "failure", "url": url}
            )
        return failed

    def _workflow_run(
        self,
        *,
        target: Path,
        gh: str,
        repository: str,
        workflow_run_id: int,
    ) -> dict[str, Any]:
        output = self._command(
            target,
            [gh, "api", f"repos/{repository}/actions/runs/{workflow_run_id}"],
        )
        try:
            payload = json.loads(output)
        except (TypeError, ValueError) as exc:
            raise WorktreeError("GitHub CLI returned invalid workflow run JSON") from exc
        if not isinstance(payload, dict):
            raise WorktreeError("GitHub CLI returned invalid workflow run JSON")
        return self._project_workflow_run(payload, repository=repository)

    def _project_workflow_run(
        self, raw: dict[str, Any], *, repository: str
    ) -> dict[str, Any]:
        run_id = raw.get("id")
        workflow_id = raw.get("workflow_id")
        attempt = raw.get("run_attempt")
        name = str(raw.get("name") or "")
        event = str(raw.get("event") or "")
        status = str(raw.get("status") or "").casefold()
        conclusion_raw = raw.get("conclusion")
        conclusion = str(conclusion_raw).casefold() if conclusion_raw is not None else None
        head_sha = str(raw.get("head_sha") or "").casefold()
        head_branch = str(raw.get("head_branch") or "")
        created_at = str(raw.get("created_at") or "")
        updated_at = str(raw.get("updated_at") or "")
        url = str(raw.get("html_url") or "")
        repository_data = raw.get("repository")
        full_name = (
            str(repository_data.get("full_name") or "")
            if isinstance(repository_data, dict) else ""
        )
        pull_numbers = self._workflow_run_pull_request_numbers(raw)
        valid_statuses = {
            "completed", "in_progress", "queued", "requested", "waiting", "pending"
        }
        valid_conclusions = {
            None, "action_required", "cancelled", "failure", "neutral", "skipped",
            "stale", "success", "timed_out", "startup_failure",
        }
        if (
            not isinstance(run_id, int) or run_id <= 0
            or not isinstance(workflow_id, int) or workflow_id <= 0
            or not isinstance(attempt, int) or attempt <= 0
            or not name or len(name) > 500 or event != "merge_group"
            or status not in valid_statuses or conclusion not in valid_conclusions
            or not re.fullmatch(r"[0-9a-f]{40}", head_sha)
            or not head_branch or len(head_branch) > 500
            or full_name.casefold() != repository.casefold()
            or len(url) > 2_000 or any(ord(char) < 32 for char in url)
        ):
            raise WorktreeError("GitHub returned an invalid merge group workflow run")
        self._github_timestamp(created_at, kind="workflow run creation")
        self._github_timestamp(updated_at, kind="workflow run update")
        return {
            "id": run_id, "workflow_id": workflow_id, "name": name,
            "run_attempt": attempt, "event": event, "status": status,
            "conclusion": conclusion, "head_sha": head_sha,
            "head_branch": head_branch, "created_at": created_at,
            "updated_at": updated_at, "url": url,
            "pull_request_numbers": pull_numbers,
        }

    @staticmethod
    def _workflow_run_pull_request_numbers(raw: dict[str, Any]) -> list[int]:
        pull_requests = raw.get("pull_requests")
        if not isinstance(pull_requests, list):
            raise WorktreeError("GitHub returned invalid workflow run pull requests")
        numbers: list[int] = []
        for item in pull_requests:
            number = item.get("number") if isinstance(item, dict) else None
            if not isinstance(number, int) or number <= 0:
                raise WorktreeError("GitHub returned an invalid workflow run pull request")
            if number not in numbers:
                numbers.append(number)
        return numbers

    @staticmethod
    def _github_timestamp(value: Any, *, kind: str) -> datetime:
        raw = str(value or "")
        if not raw or len(raw) > 100 or any(ord(char) < 32 for char in raw):
            raise WorktreeError(f"GitHub returned an invalid {kind} timestamp")
        try:
            parsed = datetime.fromisoformat(raw)
        except ValueError as exc:
            raise WorktreeError(f"GitHub returned an invalid {kind} timestamp") from exc
        if parsed.tzinfo is None:
            raise WorktreeError(f"GitHub returned an invalid {kind} timestamp")
        return parsed.astimezone(UTC)

    def _mutate_merge_queue(
        self,
        *,
        target: Path,
        gh: str,
        operation: str,
        node_id: str,
        expected_head_oid: str | None = None,
        jump: bool = False,
    ) -> None:
        if operation == "enqueuePullRequest":
            query = (
                "mutation($id:ID!,$head:GitObjectID!,$jump:Boolean!){"
                "enqueuePullRequest(input:{pullRequestId:$id,expectedHeadOid:$head,"
                "jump:$jump}){"
                "mergeQueueEntry{state}}}"
            )
            variables = [
                "-f", f"id={node_id}", "-f", f"head={expected_head_oid}",
                "-F", f"jump={'true' if jump else 'false'}",
            ]
        elif operation == "dequeuePullRequest":
            query = (
                "mutation($id:ID!){dequeuePullRequest(input:{id:$id}){"
                "mergeQueueEntry{state}}}"
            )
            variables = ["-f", f"id={node_id}"]
        else:
            raise ValueError("Unsupported merge queue operation")
        output = self._command(
            target,
            [gh, "api", "graphql", "-f", f"query={query}", *variables],
        )
        try:
            payload = json.loads(output)
        except (TypeError, ValueError) as exc:
            raise WorktreeError("GitHub CLI returned invalid merge queue mutation JSON") from exc
        data = payload.get("data") if isinstance(payload, dict) else None
        result = data.get(operation) if isinstance(data, dict) else None
        if not isinstance(result, dict) or not isinstance(result.get("mergeQueueEntry"), dict):
            raise WorktreeError("GitHub did not confirm the merge queue mutation")

    def _mutate_pull_request_branch(
        self,
        *,
        target: Path,
        gh: str,
        node_id: str,
        expected_head_oid: str,
        method: str,
        number: int,
    ) -> str:
        query = (
            "mutation($id:ID!,$head:GitObjectID!,"
            "$method:PullRequestBranchUpdateMethod!){"
            "updatePullRequestBranch(input:{pullRequestId:$id,expectedHeadOid:$head,"
            "updateMethod:$method}){pullRequest{number headRefOid}}}"
        )
        output = self._command(
            target,
            [
                gh, "api", "graphql", "-f", f"query={query}",
                "-f", f"id={node_id}", "-f", f"head={expected_head_oid}",
                "-f", f"method={method.upper()}",
            ],
        )
        try:
            payload = json.loads(output)
        except (TypeError, ValueError) as exc:
            raise WorktreeError("GitHub CLI returned invalid branch update JSON") from exc
        data = payload.get("data") if isinstance(payload, dict) else None
        result = data.get("updatePullRequestBranch") if isinstance(data, dict) else None
        pull_request = result.get("pullRequest") if isinstance(result, dict) else None
        if not isinstance(pull_request, dict) or pull_request.get("number") != number:
            raise WorktreeError("GitHub did not confirm the pull request branch update")
        head = str(pull_request.get("headRefOid") or "").casefold()
        if not re.fullmatch(r"[0-9a-f]{40}", head):
            raise WorktreeError("GitHub returned an invalid updated pull request head")
        return head

    @staticmethod
    def _validate_pr_mutation(
        pr: dict[str, Any], *, expected_head_oid: str | None = None
    ) -> None:
        if pr["state"] != "OPEN":
            raise WorktreeError("Only an open pull request can be updated")
        if pr["cross_repository"] and not pr.get("head_remote_bound"):
            raise WorktreeError(
                "Cross-repository pull request changes require explicit head remote binding"
            )
        if expected_head_oid is not None and pr["head_oid"] != expected_head_oid:
            raise WorktreeError("Pull request head changed after review")

    @staticmethod
    def _pr_receipt(pr: dict[str, Any], *, changed: bool) -> dict[str, Any]:
        return {
            key: pr[key]
            for key in (
                "repository", "number", "url", "state", "draft", "merge_state",
                "review_decision", "head", "head_oid", "base", "updated_at", "merged_at",
                "head_repository", "cross_repository",
                "head_remote", "head_remote_bound", "auto_merge_requested",
                "auto_merge_method",
            )
        } | {"changed": changed}

    def actions(self, worktree_id: str) -> list[dict[str, Any]]:
        self.get(worktree_id)
        with self._lock:
            rows = self._connection.execute(
                "SELECT * FROM worktree_actions WHERE worktree_id = ? "
                "ORDER BY created_at, action_id",
                (worktree_id,),
            ).fetchall()
        return [
            {
                **dict(row),
                "arguments": json.loads(row["arguments_json"]),
                "result": json.loads(row["result_json"]),
            }
            for row in rows
        ]

    def remove(self, worktree_id: str, *, delete_branch: bool = False) -> dict[str, Any]:
        record = self.get(worktree_id)
        if record["status"] != "active":
            raise WorktreeError("Only an active managed worktree can be removed")
        target = Path(record["worktree_path"]).resolve()
        if target == self.root or self.root not in target.parents:
            raise WorktreeError("Refusing cleanup outside the managed worktree root")
        if record["dirty"]:
            raise WorktreeDirtyError("Worktree has uncommitted changes and was preserved")
        repo_root = Path(record["repo_root"]).resolve()
        self._git(repo_root, "worktree", "remove", str(target))
        if delete_branch:
            self._git(repo_root, "branch", "-d", record["branch"])
        now = self._now()
        with self._lock, self._connection:
            self._connection.execute(
                "UPDATE managed_worktrees SET status = 'removed', removed_at = ?, updated_at = ? "
                "WHERE worktree_id = ?",
                (now, now, worktree_id),
            )
        return self.get(worktree_id)

    def close(self) -> None:
        with self._lock:
            self._connection.close()

    def _active(self, worktree_id: str) -> dict[str, Any]:
        record = self.get(worktree_id)
        if record["status"] != "active":
            raise WorktreeError("Operation requires an active managed worktree")
        return record

    @staticmethod
    def _paths(target: Path, paths: list[str]) -> list[str]:
        if not paths or len(paths) > 200:
            raise ValueError("Provide 1-200 explicit repository-relative paths")
        normalized = []
        for raw in paths:
            value = str(raw).replace("\\", "/").strip()
            path = PurePosixPath(value)
            if (
                not value
                or path.is_absolute()
                or ".." in path.parts
                or ".git" in path.parts
                or value.startswith("-")
            ):
                raise ValueError(f"Unsafe Git path: {raw}")
            resolved = (target / Path(*path.parts)).resolve()
            if resolved != target and target not in resolved.parents:
                raise ValueError(f"Git path escapes worktree: {raw}")
            canonical = path.as_posix()
            if canonical not in normalized:
                normalized.append(canonical)
        return normalized

    def _stage_result(self, target: Path, paths: list[str]) -> dict[str, Any]:
        self._git(target, "add", "--", *paths)
        return {"paths": paths, "staged": True}

    def _unstage_result(self, target: Path, paths: list[str]) -> dict[str, Any]:
        self._git(target, "restore", "--staged", "--", *paths)
        return {"paths": paths, "staged": False}

    def _action(
        self,
        record: dict[str, Any],
        kind: str,
        arguments: dict[str, Any],
        operation: Callable[[], dict[str, Any]],
    ) -> dict[str, Any]:
        action_id = f"worktree_action_{uuid4().hex}"
        now = self._now()
        with self._lock, self._connection:
            self._connection.execute(
                "INSERT INTO worktree_actions "
                "(action_id, worktree_id, kind, arguments_json, status, created_at) "
                "VALUES (?, ?, ?, ?, 'running', ?)",
                (
                    action_id,
                    record["worktree_id"],
                    kind,
                    json.dumps(arguments, ensure_ascii=False, separators=(",", ":")),
                    now,
                ),
            )
        try:
            result = operation()
        except Exception as exc:
            with self._lock, self._connection:
                self._connection.execute(
                    "UPDATE worktree_actions SET status = 'failed', error_type = ?, "
                    "finished_at = ? WHERE action_id = ?",
                    (type(exc).__name__, self._now(), action_id),
                )
            raise
        with self._lock, self._connection:
            self._connection.execute(
                "UPDATE worktree_actions SET status = 'succeeded', result_json = ?, "
                "finished_at = ? WHERE action_id = ?",
                (
                    json.dumps(result, ensure_ascii=False, separators=(",", ":")),
                    self._now(),
                    action_id,
                ),
            )
        return {"action_id": action_id, "status": "succeeded", **result}

    @staticmethod
    def _github_repository(remote_url: str) -> str | None:
        match = re.fullmatch(
            r"(?:https://github\.com/|git@github\.com:)([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?",
            remote_url.strip(),
        )
        return None if match is None else match.group(1)

    @classmethod
    def _git(cls, cwd: Path, *arguments: str) -> str:
        return cls._command(cwd, ["git", "-C", str(cwd), *arguments])

    @classmethod
    def _try_git(cls, cwd: Path, *arguments: str) -> str:
        try:
            return cls._git(cwd, *arguments)
        except WorktreeError:
            return ""

    @staticmethod
    def _sanitized_environment() -> dict[str, str]:
        return {
            key: value
            for key, value in os.environ.items()
            if not any(marker in key.upper() for marker in ("TOKEN", "SECRET", "PASSWORD", "API_KEY"))
        }

    @staticmethod
    def _command(
        cwd: Path,
        command: list[str],
        *,
        stdin: str | None = None,
    ) -> str:
        environment = WorktreeManager._sanitized_environment()
        completed = subprocess.run(
            command,
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
            shell=False,
            env=environment,
            input=stdin,
        )
        output = f"{completed.stdout}{completed.stderr}".strip()
        if completed.returncode:
            raise WorktreeError(output[:2_000] or f"git exited {completed.returncode}")
        return output

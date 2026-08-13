"""Persistent local conversation threads."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import sqlite3
from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock
from typing import Any

from capabilities.task_permissions import empty_task_permission_policy
from context.session_index import SessionSummaryIndex
from core.safety.trust import redact_data

_SAFE_THREAD_ID = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")
_UNSET = object()
logger = logging.getLogger(__name__)


class SessionProjectMoveConflict(ValueError):
    """The requested project move conflicts with the stored Session revision."""


class SessionStore:
    """Store one atomic JSON document per AG-UI thread."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self._lock = Lock()
        self._summary_index: SessionSummaryIndex | None = None
        self._repair_summary_index_unlocked()
        self._recover_sidebar_reorder_unlocked()

    def _repair_summary_index_unlocked(self) -> bool:
        try:
            index = SessionSummaryIndex(self.root)
            index.reconcile()
        except (OSError, sqlite3.Error) as exc:
            logger.warning("Session summary index unavailable: %s", type(exc).__name__)
            self._summary_index = None
            return False
        self._summary_index = index
        return True

    def _path(self, thread_id: str) -> Path:
        filename = (
            thread_id
            if _SAFE_THREAD_ID.fullmatch(thread_id)
            else hashlib.sha256(thread_id.encode()).hexdigest()
        )
        return self.root / f"{filename}.json"

    def load(self, thread_id: str) -> dict[str, Any]:
        """Load a thread or return a new empty session."""
        with self._lock:
            return self._load_unlocked(thread_id)

    def _load_unlocked(self, thread_id: str) -> dict[str, Any]:
        path = self._path(thread_id)
        if not path.exists():
            return {
                "thread_id": thread_id,
                "messages": [],
                "state": {},
                "summary": {},
                "metadata": self._metadata_defaults(),
                "updated_at": None,
            }
        data = json.loads(path.read_text(encoding="utf-8"))
        data["metadata"] = self._normalize_metadata(data)
        return data

    @staticmethod
    def _metadata_defaults(created_at: str | None = None) -> dict[str, Any]:
        return {
            "title": None,
            "pinned": False,
            "archived": False,
            "created_at": created_at,
            "archived_at": None,
            "parent_thread_id": None,
            "forked_at": None,
            "collaboration_mode": "build",
            "collaboration_mode_source": "system",
            "collaboration_mode_project_path": None,
            "task_permissions": empty_task_permission_policy(),
            "task_permissions_updated_at": None,
            "handoff_transfer_id": None,
            "handoff_source_host_id": None,
            "handoff_source_thread_id": None,
            "handoff_source_revision": None,
            "handoff_source_mode": None,
            "handoff_imported_at": None,
            "goal_handoff_transfer_id": None,
            "goal_handoff_status": None,
            "goal_handoff_updated_at": None,
            "sidebar_order": None,
            "project_move_id": None,
            "project_move_source_project_id": None,
            "project_move_target_project_id": None,
            "project_moved_at": None,
            "deleted": False,
            "deleted_at": None,
        }

    def _normalize_metadata(self, data: dict[str, Any]) -> dict[str, Any]:
        existing = data.get("metadata")
        metadata = self._metadata_defaults(str(data.get("updated_at") or "") or None)
        if isinstance(existing, dict):
            metadata.update(
                {
                    key: existing[key]
                    for key in metadata
                    if key in existing
                }
            )
        metadata["title"] = str(metadata["title"]).strip() if metadata["title"] else None
        metadata["pinned"] = bool(metadata["pinned"])
        metadata["archived"] = bool(metadata["archived"])
        if metadata["collaboration_mode"] not in {"plan", "build"}:
            metadata["collaboration_mode"] = "build"
        if metadata["collaboration_mode_source"] not in {"system", "project", "user"}:
            metadata["collaboration_mode_source"] = "system"
        if metadata["collaboration_mode_source"] != "project":
            metadata["collaboration_mode_project_path"] = None
        if not isinstance(metadata.get("task_permissions"), dict):
            metadata["task_permissions"] = {
                **empty_task_permission_policy(),
                "rules_status": "invalid_blocked",
            }
        if not metadata["archived"]:
            metadata["archived_at"] = None
        sidebar_order = metadata.get("sidebar_order")
        metadata["sidebar_order"] = (
            sidebar_order
            if isinstance(sidebar_order, int)
            and not isinstance(sidebar_order, bool)
            and sidebar_order >= 0
            else None
        )
        return metadata

    def save(
        self,
        thread_id: str,
        messages: list[dict[str, Any]],
        state: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Atomically persist messages and task state."""
        with self._lock:
            return self._save_unlocked(thread_id, messages, state)

    def _save_unlocked(
        self,
        thread_id: str,
        messages: list[dict[str, Any]],
        state: dict[str, Any] | None,
    ) -> dict[str, Any]:
        existing = self._load_unlocked(thread_id)
        if existing.get("metadata", {}).get("deleted"):
            raise ValueError("Session was permanently deleted")
        now = datetime.now(UTC).isoformat()
        metadata = self._normalize_metadata(existing)
        metadata["created_at"] = metadata.get("created_at") or now
        data: dict[str, Any] = {
            "thread_id": thread_id,
            "messages": messages,
            "state": state or {},
            "summary": dict(existing.get("summary") or {}),
            "metadata": metadata,
            "updated_at": now,
        }
        if self._path(thread_id).exists() and (
            self._sidebar_lane(existing)[0] != self._sidebar_lane(data)[0]
        ):
            metadata["sidebar_order"] = None
        return self._write_unlocked(thread_id, data)

    def update_metadata(
        self,
        thread_id: str,
        *,
        title: str | None | object = _UNSET,
        pinned: bool | object = _UNSET,
        archived: bool | object = _UNSET,
    ) -> dict[str, Any] | None:
        """Atomically mutate user-facing task metadata for an existing session."""
        with self._lock:
            if not self._path(thread_id).exists():
                return None
            data = self._load_unlocked(thread_id)
            if data.get("metadata", {}).get("deleted"):
                return None
            metadata = self._normalize_metadata(data)
            now = datetime.now(UTC).isoformat()
            if title is not _UNSET:
                if title is None:
                    metadata["title"] = None
                else:
                    normalized_title = str(title).strip()
                    if not normalized_title or len(normalized_title) > 120:
                        raise ValueError("Session title must contain 1 to 120 characters")
                    metadata["title"] = normalized_title
            if pinned is not _UNSET:
                next_pinned = bool(pinned)
                if next_pinned != metadata["pinned"]:
                    metadata["sidebar_order"] = None
                metadata["pinned"] = next_pinned
            if archived is not _UNSET:
                next_archived = bool(archived)
                if next_archived != metadata["archived"]:
                    metadata["sidebar_order"] = None
                metadata["archived"] = next_archived
                metadata["archived_at"] = now if next_archived else None
            metadata["created_at"] = metadata.get("created_at") or data.get("updated_at") or now
            data["metadata"] = metadata
            data["updated_at"] = now
            return self._write_unlocked(thread_id, data)

    def move_project(
        self,
        thread_id: str,
        *,
        move_id: str,
        expected_updated_at: str,
        project_context: dict[str, Any],
    ) -> tuple[dict[str, Any], bool]:
        """Atomically rebind one idle Session to a new project in safe Plan mode."""
        with self._lock:
            path = self._path(thread_id)
            if not path.exists():
                raise FileNotFoundError(thread_id)
            data = self._load_unlocked(thread_id)
            metadata = self._normalize_metadata(data)
            if metadata.get("deleted"):
                raise FileNotFoundError(thread_id)

            target_project_id = str(project_context.get("project_id") or "") or None
            if metadata.get("project_move_id") == move_id:
                if metadata.get("project_move_target_project_id") != target_project_id:
                    raise SessionProjectMoveConflict(
                        "Move ID was already used for a different target project"
                    )
                return data, False
            if data.get("updated_at") != expected_updated_at:
                raise SessionProjectMoveConflict(
                    "Session changed after the move dialog opened; review and retry"
                )

            state = data.get("state") if isinstance(data.get("state"), dict) else {}
            source = (
                state.get("project_context")
                if isinstance(state.get("project_context"), dict)
                else {}
            )
            source_project_id = str(source.get("project_id") or "") or None
            source_path = str(source.get("project_path") or "").strip()
            target_path = str(project_context.get("project_path") or "").strip()
            if source_project_id and target_project_id:
                same_project = source_project_id == target_project_id
            else:
                same_project = os.path.normcase(source_path) == os.path.normcase(target_path)
            if same_project:
                raise SessionProjectMoveConflict("Session is already in the target project")

            now = datetime.now(UTC).isoformat()
            metadata["collaboration_mode"] = "plan"
            metadata["collaboration_mode_source"] = "user"
            metadata["collaboration_mode_project_path"] = None
            metadata["task_permissions"] = empty_task_permission_policy()
            metadata["task_permissions_updated_at"] = now
            metadata["sidebar_order"] = None
            metadata["project_move_id"] = move_id
            metadata["project_move_source_project_id"] = source_project_id
            metadata["project_move_target_project_id"] = target_project_id
            metadata["project_moved_at"] = now
            metadata["created_at"] = metadata.get("created_at") or data.get("updated_at") or now

            data["metadata"] = metadata
            data["state"] = {
                "task_type": "pending",
                "agent": None,
                "project_context": deepcopy(project_context),
                "collaboration_mode": "plan",
            }
            data["updated_at"] = now
            return self._write_unlocked(thread_id, data), True

    @property
    def _sidebar_reorder_journal_path(self) -> Path:
        return self.root / ".sidebar-reorder.json"

    @staticmethod
    def _sidebar_lane(data: dict[str, Any]) -> tuple[str, bool, bool]:
        state = data.get("state") if isinstance(data.get("state"), dict) else {}
        project = (
            state.get("project_context")
            if isinstance(state.get("project_context"), dict)
            else {}
        )
        project_id = str(project.get("project_id") or "").strip()
        project_path = str(project.get("project_path") or "").strip()
        thread_id = str(data.get("thread_id") or "")
        if project_id:
            project_key = f"id:{project_id}"
        elif project_path:
            project_key = f"path:{os.path.normcase(str(Path(project_path)))}"
        elif thread_id.startswith("remote-mobile"):
            project_key = "bucket:mobile"
        else:
            project_key = "bucket:personal"
        metadata = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
        return project_key, bool(metadata.get("archived")), bool(metadata.get("pinned"))

    @staticmethod
    def _ordered_sidebar_lane(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        unranked = [
            item
            for item in items
            if item.get("metadata", {}).get("sidebar_order") is None
        ]
        ranked = [
            item
            for item in items
            if item.get("metadata", {}).get("sidebar_order") is not None
        ]
        unranked.sort(
            key=lambda item: (
                str(item.get("updated_at") or ""),
                str(item.get("thread_id") or ""),
            ),
            reverse=True,
        )
        ranked.sort(
            key=lambda item: (
                int(item["metadata"]["sidebar_order"]),
                str(item.get("thread_id") or ""),
            )
        )
        return [*unranked, *ranked]

    def _write_sidebar_reorder_journal_unlocked(
        self,
        updates: list[dict[str, Any]],
    ) -> None:
        journal = self._sidebar_reorder_journal_path
        temporary = journal.with_suffix(".tmp")
        temporary.write_text(
            json.dumps(
                {"schema_version": 1, "updates": updates},
                ensure_ascii=False,
                separators=(",", ":"),
            ),
            encoding="utf-8",
        )
        temporary.replace(journal)

    def _apply_sidebar_reorder_updates_unlocked(
        self,
        updates: list[dict[str, Any]],
    ) -> None:
        for update in updates:
            thread_id = str(update["thread_id"])
            path = self._path(thread_id)
            if not path.exists():
                continue
            data = self._load_unlocked(thread_id)
            if data.get("metadata", {}).get("deleted"):
                continue
            metadata = self._normalize_metadata(data)
            metadata["sidebar_order"] = int(update["sidebar_order"])
            data["metadata"] = metadata
            self._write_unlocked(thread_id, data)

    def _recover_sidebar_reorder_unlocked(self) -> None:
        journal = self._sidebar_reorder_journal_path
        if not journal.is_file():
            return
        try:
            payload = json.loads(journal.read_text(encoding="utf-8"))
            updates = payload["updates"]
            if payload.get("schema_version") != 1 or not isinstance(updates, list):
                raise ValueError("invalid sidebar reorder journal")
            normalized = []
            for update in updates:
                thread_id = str(update.get("thread_id") or "")
                order = update.get("sidebar_order")
                if (
                    not thread_id
                    or len(thread_id) > 200
                    or not isinstance(order, int)
                    or isinstance(order, bool)
                    or order < 0
                ):
                    raise ValueError("invalid sidebar reorder journal entry")
                normalized.append({"thread_id": thread_id, "sidebar_order": order})
        except (ValueError, TypeError, KeyError, json.JSONDecodeError) as exc:
            logger.warning("Sidebar reorder recovery discarded invalid journal: %s", type(exc).__name__)
            journal.unlink(missing_ok=True)
            return
        self._apply_sidebar_reorder_updates_unlocked(normalized)
        journal.unlink(missing_ok=True)

    def reorder_sidebar(
        self,
        thread_id: str,
        *,
        before_thread_id: str | None = None,
        after_thread_id: str | None = None,
    ) -> dict[str, Any]:
        """Persist one relative move across the complete authoritative task lane."""
        if (before_thread_id is None) == (after_thread_id is None):
            raise ValueError("Exactly one sidebar anchor is required")
        anchor_thread_id = str(before_thread_id or after_thread_id)
        if anchor_thread_id == thread_id:
            raise ValueError("A task cannot be ordered relative to itself")
        with self._lock:
            if not self._path(thread_id).exists() or not self._path(anchor_thread_id).exists():
                raise FileNotFoundError(thread_id if not self._path(thread_id).exists() else anchor_thread_id)
            source = self._load_unlocked(thread_id)
            anchor = self._load_unlocked(anchor_thread_id)
            if source.get("metadata", {}).get("deleted") or anchor.get("metadata", {}).get("deleted"):
                raise FileNotFoundError(thread_id)
            lane = self._sidebar_lane(source)
            if self._sidebar_lane(anchor) != lane:
                raise ValueError("Tasks can only be reordered inside the same sidebar lane")
            lane_items = []
            for path in self.root.glob("*.json"):
                try:
                    data = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, ValueError, TypeError):
                    continue
                if not isinstance(data, dict) or not data.get("thread_id"):
                    continue
                data["metadata"] = self._normalize_metadata(data)
                if data["metadata"].get("deleted") or self._sidebar_lane(data) != lane:
                    continue
                lane_items.append(data)
            ordered = self._ordered_sidebar_lane(lane_items)
            moved = next(item for item in ordered if item["thread_id"] == thread_id)
            ordered.remove(moved)
            anchor_index = next(
                index
                for index, item in enumerate(ordered)
                if item["thread_id"] == anchor_thread_id
            )
            ordered.insert(anchor_index if before_thread_id else anchor_index + 1, moved)
            updates = [
                {"thread_id": item["thread_id"], "sidebar_order": index}
                for index, item in enumerate(ordered)
                if item["metadata"].get("sidebar_order") != index
            ]
            if updates:
                self._write_sidebar_reorder_journal_unlocked(updates)
                self._apply_sidebar_reorder_updates_unlocked(updates)
                self._sidebar_reorder_journal_path.unlink(missing_ok=True)
            return self._load_unlocked(thread_id)

    def set_collaboration_mode(self, thread_id: str, mode: str) -> dict[str, Any]:
        """Persist a task mode, creating an otherwise empty task when needed."""
        if mode not in {"plan", "build"}:
            raise ValueError("Collaboration mode must be plan or build")
        with self._lock:
            data = self._load_unlocked(thread_id)
            if data.get("metadata", {}).get("deleted"):
                raise ValueError("Session was permanently deleted")
            now = datetime.now(UTC).isoformat()
            metadata = self._normalize_metadata(data)
            metadata["collaboration_mode"] = mode
            metadata["collaboration_mode_source"] = "user"
            metadata["collaboration_mode_project_path"] = None
            metadata["created_at"] = metadata.get("created_at") or now
            data["metadata"] = metadata
            data["updated_at"] = now
            return self._write_unlocked(thread_id, data)

    def set_task_permissions(
        self,
        thread_id: str,
        policy: dict[str, Any],
    ) -> dict[str, Any]:
        """Persist one already-validated narrowing overlay for an idle task."""
        with self._lock:
            data = self._load_unlocked(thread_id)
            if data.get("metadata", {}).get("deleted"):
                raise ValueError("Session was permanently deleted")
            now = datetime.now(UTC).isoformat()
            metadata = self._normalize_metadata(data)
            metadata["task_permissions"] = deepcopy(policy)
            metadata["task_permissions_updated_at"] = now
            metadata["created_at"] = metadata.get("created_at") or now
            data["metadata"] = metadata
            data["updated_at"] = now
            return self._write_unlocked(thread_id, data)

    def clear_task_permissions(self, thread_id: str) -> dict[str, Any]:
        """Restore global inheritance without changing user-level permissions."""
        return self.set_task_permissions(thread_id, empty_task_permission_policy())

    def resolve_collaboration_mode(
        self,
        thread_id: str,
        *,
        project_default: str | None,
        project_path: str | None,
    ) -> dict[str, Any]:
        """Apply project/system default unless this task has a user override."""
        if project_default not in {None, "plan", "build"}:
            raise ValueError("Project default mode must be plan, build, or null")
        with self._lock:
            data = self._load_unlocked(thread_id)
            if data.get("metadata", {}).get("deleted"):
                raise ValueError("Session was permanently deleted")
            metadata = self._normalize_metadata(data)
            if metadata["collaboration_mode_source"] != "user":
                metadata["collaboration_mode"] = project_default or "build"
                metadata["collaboration_mode_source"] = (
                    "project" if project_default is not None and project_path else "system"
                )
                metadata["collaboration_mode_project_path"] = (
                    str(Path(project_path).resolve())
                    if metadata["collaboration_mode_source"] == "project"
                    else None
                )
                now = datetime.now(UTC).isoformat()
                metadata["created_at"] = metadata.get("created_at") or now
                data["metadata"] = metadata
                data["updated_at"] = now
                return self._write_unlocked(thread_id, data)
            data["metadata"] = metadata
            return data

    def fork(
        self,
        source_thread_id: str,
        destination_thread_id: str,
        *,
        title: str | None = None,
    ) -> dict[str, Any] | None:
        """Create an independent session snapshot with explicit parent provenance."""
        with self._lock:
            if not self._path(source_thread_id).exists():
                return None
            if self._path(destination_thread_id).exists():
                raise FileExistsError(destination_thread_id)
            source = self._load_unlocked(source_thread_id)
            if source.get("metadata", {}).get("deleted"):
                return None
            now = datetime.now(UTC).isoformat()
            source_title = str(source["metadata"].get("title") or "").strip()
            if not source_title:
                source_title = next(
                    (
                        str(message.get("content") or "").strip()
                        for message in source.get("messages", [])
                        if message.get("role") == "user"
                        and str(message.get("content") or "").strip()
                    ),
                    "新任务",
                )
            fork_title = str(title).strip() if title is not None else f"{source_title[:112]}（分支）"
            if not fork_title or len(fork_title) > 120:
                raise ValueError("Session title must contain 1 to 120 characters")
            forked = deepcopy(source)
            forked["thread_id"] = destination_thread_id
            forked["metadata"] = {
                **self._metadata_defaults(now),
                "title": fork_title,
                "parent_thread_id": source_thread_id,
                "forked_at": now,
                "collaboration_mode": source["metadata"]["collaboration_mode"],
                "collaboration_mode_source": source["metadata"][
                    "collaboration_mode_source"
                ],
                "collaboration_mode_project_path": source["metadata"][
                    "collaboration_mode_project_path"
                ],
                "task_permissions": deepcopy(
                    source["metadata"]["task_permissions"]
                ),
                "task_permissions_updated_at": source["metadata"].get(
                    "task_permissions_updated_at"
                ),
            }
            forked["updated_at"] = now
            return self._write_unlocked(destination_thread_id, forked)

    def import_handoff(
        self,
        thread_id: str,
        *,
        bundle: dict[str, Any],
        project_context: dict[str, Any],
        goal_handoff: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any], bool]:
        """Create one fail-safe local task, or return its exact idempotent retry."""
        with self._lock:
            transfer_id = str(bundle["transfer_id"])
            if self._path(thread_id).exists():
                existing = self._load_unlocked(thread_id)
                metadata = existing.get("metadata", {})
                if (
                    not metadata.get("deleted")
                    and metadata.get("handoff_transfer_id") == transfer_id
                    and metadata.get("handoff_source_revision")
                    == bundle["source_revision"]
                ):
                    return existing, False
                raise FileExistsError(thread_id)
            now = datetime.now(UTC).isoformat()
            imported_messages = [
                {
                    "id": f"{transfer_id}.{index}",
                    "role": message["role"],
                    "content": message["content"],
                }
                for index, message in enumerate(bundle["session"]["messages"])
            ]
            state = {
                "task_type": "pending",
                "agent": None,
                "project_context": deepcopy(project_context),
                "collaboration_mode": "plan",
            }
            if goal_handoff is not None:
                state["goal_handoff_pending"] = deepcopy(goal_handoff)
            data = {
                "thread_id": thread_id,
                "messages": imported_messages,
                "state": state,
                "summary": {},
                "metadata": {
                    **self._metadata_defaults(now),
                    "title": bundle["session"].get("title"),
                    "collaboration_mode": "plan",
                    "collaboration_mode_source": "user",
                    "handoff_transfer_id": transfer_id,
                    "handoff_source_host_id": bundle["source_host_id"],
                    "handoff_source_thread_id": bundle["source_thread_id"],
                    "handoff_source_revision": bundle["source_revision"],
                    "handoff_source_mode": bundle["session"]["source_mode"],
                    "handoff_imported_at": now,
                    "goal_handoff_transfer_id": (
                        goal_handoff.get("transfer_id") if goal_handoff else None
                    ),
                    "goal_handoff_status": "pending" if goal_handoff else None,
                    "goal_handoff_updated_at": now if goal_handoff else None,
                },
                "updated_at": now,
            }
            return self._write_unlocked(thread_id, data), True

    def stage_goal_handoff(
        self,
        thread_id: str,
        *,
        session_transfer_id: str,
        goal_bundle: dict[str, Any],
    ) -> dict[str, Any]:
        """Persist the Goal import outbox before Goal SQLite is mutated."""
        with self._lock:
            if not self._path(thread_id).exists():
                raise FileNotFoundError(thread_id)
            data = self._load_unlocked(thread_id)
            metadata = data.get("metadata", {})
            if metadata.get("deleted"):
                raise ValueError("Session was permanently deleted")
            if metadata.get("handoff_transfer_id") != session_transfer_id:
                raise ValueError("Goal handoff Session provenance does not match")
            transfer_id = str(goal_bundle["transfer_id"])
            existing = metadata.get("goal_handoff_transfer_id")
            if existing and existing != transfer_id:
                raise ValueError("Session already contains another Goal handoff")
            if (
                existing == transfer_id
                and metadata.get("goal_handoff_status") == "complete"
            ):
                return data
            if (
                existing == transfer_id
                and metadata.get("goal_handoff_status") == "pending"
                and data.get("state", {}).get("goal_handoff_pending") == goal_bundle
            ):
                return data
            now = datetime.now(UTC).isoformat()
            state = dict(data.get("state") or {})
            state["goal_handoff_pending"] = deepcopy(goal_bundle)
            metadata["goal_handoff_transfer_id"] = transfer_id
            metadata["goal_handoff_status"] = "pending"
            metadata["goal_handoff_updated_at"] = now
            data["state"] = state
            data["metadata"] = metadata
            data["updated_at"] = now
            return self._write_unlocked(thread_id, data)

    def finish_goal_handoff(
        self,
        thread_id: str,
        *,
        transfer_id: str,
        status: str = "complete",
    ) -> dict[str, Any]:
        """Complete or conflict one staged Goal import without losing provenance."""
        if status not in {"complete", "conflict"}:
            raise ValueError("Goal handoff status is invalid")
        with self._lock:
            data = self._load_unlocked(thread_id)
            metadata = data.get("metadata", {})
            if metadata.get("goal_handoff_transfer_id") != transfer_id:
                raise ValueError("Goal handoff transfer does not match Session")
            state = dict(data.get("state") or {})
            if (
                metadata.get("goal_handoff_status") == status
                and (status != "complete" or "goal_handoff_pending" not in state)
            ):
                return data
            now = datetime.now(UTC).isoformat()
            if status == "complete":
                state.pop("goal_handoff_pending", None)
            metadata["goal_handoff_status"] = status
            metadata["goal_handoff_updated_at"] = now
            data["state"] = state
            data["metadata"] = metadata
            data["updated_at"] = now
            return self._write_unlocked(thread_id, data)

    def pending_goal_handoffs(self) -> list[tuple[str, dict[str, Any]]]:
        """Return durable Goal-import outbox rows for startup reconciliation."""
        result: list[tuple[str, dict[str, Any]]] = []
        candidates = [
            str(summary["thread_id"])
            for summary in self.list_session_summaries(include_archived=True)
            if summary.get("metadata", {}).get("goal_handoff_status") == "pending"
        ]
        for thread_id in candidates:
            session = self.load(thread_id)
            metadata = session.get("metadata", {})
            pending = session.get("state", {}).get("goal_handoff_pending")
            if metadata.get("goal_handoff_status") == "pending" and isinstance(
                pending, dict
            ):
                result.append((thread_id, deepcopy(pending)))
        return result

    def discard_conflicting_goal_handoff(self, thread_id: str) -> dict[str, Any] | None:
        """Remove retained bundle content after a user abandons one conflict."""
        with self._lock:
            if not self._path(thread_id).exists():
                return None
            data = self._load_unlocked(thread_id)
            metadata = data.get("metadata", {})
            if metadata.get("goal_handoff_status") != "conflict":
                raise ValueError("Only a conflicting Goal handoff can be discarded")
            now = datetime.now(UTC).isoformat()
            state = dict(data.get("state") or {})
            state.pop("goal_handoff_pending", None)
            metadata["goal_handoff_status"] = "discarded"
            metadata["goal_handoff_updated_at"] = now
            data["state"] = state
            data["metadata"] = metadata
            data["updated_at"] = now
            return self._write_unlocked(thread_id, data)

    def list_sessions(self) -> list[dict[str, Any]]:
        """Return live session documents ordered by most recent activity."""
        with self._lock:
            sessions: list[dict[str, Any]] = []
            for path in self.root.glob("*.json"):
                try:
                    data = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, ValueError, TypeError):
                    continue
                if not isinstance(data, dict) or not data.get("thread_id"):
                    continue
                data["metadata"] = self._normalize_metadata(data)
                if data["metadata"].get("deleted"):
                    continue
                sessions.append(data)
            sessions.sort(key=lambda item: str(item.get("updated_at") or ""), reverse=True)
            return sessions

    def list_session_summaries(
        self,
        *,
        include_archived: bool = False,
        archived_only: bool = False,
        query: str = "",
    ) -> list[dict[str, Any]]:
        """Return compact indexed rows without reading full Session documents."""
        with self._lock:
            if self._summary_index is None and not self._repair_summary_index_unlocked():
                return self._fallback_summaries_unlocked(
                    include_archived=include_archived,
                    archived_only=archived_only,
                    query=query,
                )
            assert self._summary_index is not None
            try:
                return self._summary_index.list(
                    include_archived=include_archived,
                    archived_only=archived_only,
                    query=query,
                )
            except (OSError, sqlite3.Error):
                self._summary_index = None
                if self._repair_summary_index_unlocked():
                    assert self._summary_index is not None
                    return self._summary_index.list(
                        include_archived=include_archived,
                        archived_only=archived_only,
                        query=query,
                    )
                return self._fallback_summaries_unlocked(
                    include_archived=include_archived,
                    archived_only=archived_only,
                    query=query,
                )

    def _fallback_summaries_unlocked(
        self,
        *,
        include_archived: bool,
        archived_only: bool,
        query: str,
    ) -> list[dict[str, Any]]:
        summaries: list[dict[str, Any]] = []
        for path in self.root.glob("*.json"):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError, TypeError):
                continue
            if not isinstance(data, dict):
                continue
            data["metadata"] = self._normalize_metadata(data)
            metadata = data["metadata"]
            if metadata.get("deleted"):
                continue
            archived = bool(metadata.get("archived"))
            if archived_only and not archived:
                continue
            if not include_archived and archived:
                continue
            summaries.append(SessionSummaryIndex.projection(data))
        terms = [term for term in query.casefold().split() if term]
        if terms:
            summaries = [
                item
                for item in summaries
                if all(term in SessionSummaryIndex.search_text(item) for term in terms)
            ]
        summaries.sort(
            key=lambda item: (
                str(item.get("updated_at") or ""),
                str(item.get("thread_id") or ""),
            ),
            reverse=True,
        )
        summaries.sort(
            key=lambda item: (
                not bool(item.get("metadata", {}).get("pinned")),
                0
                if item.get("metadata", {}).get("sidebar_order") is None
                else 1,
                item.get("metadata", {}).get("sidebar_order") or 0,
            )
        )
        return summaries

    def deleted_thread_ids(self) -> set[str]:
        """Return tombstoned identities from the derived index."""
        with self._lock:
            if self._summary_index is None and not self._repair_summary_index_unlocked():
                return self._fallback_thread_ids_unlocked(deleted_only=True)
            assert self._summary_index is not None
            try:
                return self._summary_index.deleted_thread_ids()
            except (OSError, sqlite3.Error):
                self._summary_index = None
                return self._fallback_thread_ids_unlocked(deleted_only=True)

    def known_thread_ids(self) -> set[str]:
        """Return every live, archived, or tombstoned indexed identity."""
        with self._lock:
            if self._summary_index is None and not self._repair_summary_index_unlocked():
                return self._fallback_thread_ids_unlocked(deleted_only=False)
            assert self._summary_index is not None
            try:
                return self._summary_index.known_thread_ids()
            except (OSError, sqlite3.Error):
                self._summary_index = None
                return self._fallback_thread_ids_unlocked(deleted_only=False)

    def _fallback_thread_ids_unlocked(self, *, deleted_only: bool) -> set[str]:
        thread_ids: set[str] = set()
        for path in self.root.glob("*.json"):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError, TypeError):
                continue
            if not isinstance(data, dict) or not data.get("thread_id"):
                continue
            deleted = bool(self._normalize_metadata(data).get("deleted"))
            if not deleted_only or deleted:
                thread_ids.add(str(data["thread_id"]))
        return thread_ids

    def is_deleted(self, thread_id: str) -> bool:
        with self._lock:
            if not self._path(thread_id).exists():
                return False
            return bool(self._load_unlocked(thread_id).get("metadata", {}).get("deleted"))

    def _write_unlocked(
        self,
        thread_id: str,
        data: dict[str, Any],
    ) -> dict[str, Any]:
        path = self._path(thread_id)
        temporary = path.with_suffix(".tmp")
        safe_data = redact_data(data)
        temporary.write_text(
            json.dumps(safe_data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        temporary.replace(path)
        try:
            if self._summary_index is None and not self._repair_summary_index_unlocked():
                return safe_data
            assert self._summary_index is not None
            self._summary_index.upsert(path, safe_data)
        except (OSError, sqlite3.Error) as exc:
            logger.warning("Session summary index update failed: %s", type(exc).__name__)
            self._summary_index = None
        return safe_data

    def compare_and_swap_summary(
        self,
        thread_id: str,
        expected_revision: int,
        summary: dict[str, Any],
    ) -> bool:
        """Write a summary only when the stored revision still matches."""
        with self._lock:
            path = self._path(thread_id)
            if not path.exists():
                return False
            data = self._load_unlocked(thread_id)
            if data.get("metadata", {}).get("deleted"):
                return False
            current = data.get("summary") or {}
            try:
                revision = int(current.get("revision", 0))
            except (TypeError, ValueError):
                return False
            if revision != expected_revision:
                return False
            data["summary"] = dict(summary)
            data["updated_at"] = datetime.now(UTC).isoformat()
            self._write_unlocked(thread_id, data)
            return True

    def delete(self, thread_id: str) -> bool:
        """Erase mutable content and retain a content-free history tombstone."""
        with self._lock:
            path = self._path(thread_id)
            if not path.exists():
                return False
            existing = self._load_unlocked(thread_id)
            if existing.get("metadata", {}).get("deleted"):
                return False
            now = datetime.now(UTC).isoformat()
            tombstone = {
                "thread_id": thread_id,
                "messages": [],
                "state": {},
                "summary": {},
                "metadata": {
                    **self._metadata_defaults(existing.get("metadata", {}).get("created_at")),
                    "deleted": True,
                    "deleted_at": now,
                },
                "updated_at": now,
            }
            self._write_unlocked(thread_id, tombstone)
            return True

    def merge_messages(
        self,
        thread_id: str,
        incoming: list[dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        """Merge persisted and client messages by stable message ID."""
        with self._lock:
            return self._merge_unlocked(thread_id, incoming)

    def _merge_unlocked(
        self,
        thread_id: str,
        incoming: list[dict[str, Any]] | None,
    ) -> list[dict[str, Any]]:
        saved = list(self._load_unlocked(thread_id).get("messages", []))
        known_ids = {item.get("id") for item in saved if item.get("id")}
        for item in incoming or []:
            message_id = item.get("id")
            if message_id and message_id in known_ids:
                continue
            saved.append(item)
            if message_id:
                known_ids.add(message_id)
        return saved

    def merge_and_save(
        self,
        thread_id: str,
        incoming: list[dict[str, Any]] | None,
        state: dict[str, Any] | None = None,
        *,
        append: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Atomically merge messages and persist one optional appended message."""
        with self._lock:
            messages = self._merge_unlocked(thread_id, incoming)
            if append is not None:
                message_id = append.get("id")
                known_ids = {
                    item.get("id") for item in messages if item.get("id")
                }
                if not message_id or message_id not in known_ids:
                    messages.append(append)
            return self._save_unlocked(thread_id, messages, state)

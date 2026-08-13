"""Persistent local project defaults without mutating user repositories."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

ProjectMode = Literal["plan", "build"]


class ProjectProfileStore:
    """Store explicit per-project defaults and content-free audit events."""

    def __init__(self, database: str | Path) -> None:
        self.database = Path(database)
        self.database.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS project_profiles (
                    project_path TEXT PRIMARY KEY,
                    default_mode TEXT NOT NULL CHECK(default_mode IN ('plan', 'build')),
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS project_profile_events (
                    event_id TEXT PRIMARY KEY,
                    project_path TEXT NOT NULL,
                    action TEXT NOT NULL,
                    default_mode TEXT,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_project_profile_events_path
                ON project_profile_events(project_path, created_at);
                CREATE TABLE IF NOT EXISTS project_guidance_events (
                    event_id TEXT PRIMARY KEY,
                    project_path TEXT NOT NULL,
                    thread_id TEXT NOT NULL,
                    target_path TEXT NOT NULL,
                    action TEXT NOT NULL,
                    before_sha256 TEXT,
                    after_sha256 TEXT,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_project_guidance_events_path
                ON project_guidance_events(project_path, created_at);
                CREATE TABLE IF NOT EXISTS project_guidance_versions (
                    version_id TEXT PRIMARY KEY,
                    project_path TEXT NOT NULL,
                    target_path TEXT NOT NULL,
                    thread_id TEXT NOT NULL,
                    sha256 TEXT NOT NULL,
                    content BLOB NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(target_path, sha256)
                );
                CREATE INDEX IF NOT EXISTS idx_project_guidance_versions_target
                ON project_guidance_versions(target_path, created_at DESC);
                CREATE TABLE IF NOT EXISTS project_guidance_history_events (
                    event_id TEXT PRIMARY KEY,
                    project_path TEXT NOT NULL,
                    target_path TEXT NOT NULL,
                    action TEXT NOT NULL,
                    version_sha256 TEXT,
                    deleted_count INTEGER NOT NULL,
                    created_at TEXT NOT NULL
                );
                """
            )

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database, timeout=30)
        connection.row_factory = sqlite3.Row
        return connection

    @staticmethod
    def _now() -> str:
        return datetime.now(UTC).isoformat()

    @staticmethod
    def _path(project_path: str | Path) -> str:
        path = str(Path(project_path).expanduser().resolve())
        if len(path) > 2_000:
            raise ValueError("Project path is too long")
        return path

    def get(self, project_path: str | Path) -> dict[str, Any]:
        path = self._path(project_path)
        with self._connect() as connection:
            row = connection.execute(
                "SELECT default_mode, updated_at FROM project_profiles WHERE project_path = ?",
                (path,),
            ).fetchone()
        stored_mode = str(row["default_mode"]) if row else None
        valid = stored_mode in {"plan", "build"}
        return {
            "project_path": path,
            "configured": row is not None and valid,
            "default_mode": stored_mode if valid else None,
            "effective_default_mode": stored_mode if valid else "build",
            "configuration_error": "invalid_default_mode" if row and not valid else None,
            "updated_at": str(row["updated_at"]) if row else None,
        }

    def set_default_mode(
        self,
        project_path: str | Path,
        mode: ProjectMode | None,
    ) -> dict[str, Any]:
        path = self._path(project_path)
        if mode not in {None, "plan", "build"}:
            raise ValueError("Project default mode must be plan, build, or null")
        now = self._now()
        with self._connect() as connection:
            if mode is None:
                connection.execute(
                    "DELETE FROM project_profiles WHERE project_path = ?",
                    (path,),
                )
                action = "reset_default_mode"
            else:
                connection.execute(
                    """
                    INSERT INTO project_profiles(project_path, default_mode, updated_at)
                    VALUES (?, ?, ?)
                    ON CONFLICT(project_path) DO UPDATE SET
                        default_mode=excluded.default_mode,
                        updated_at=excluded.updated_at
                    """,
                    (path, mode, now),
                )
                action = "set_default_mode"
            connection.execute(
                "INSERT INTO project_profile_events VALUES (?, ?, ?, ?, ?)",
                (f"project_event_{uuid4().hex}", path, action, mode, now),
            )
        return self.get(path)

    def events(self, project_path: str | Path, *, limit: int = 20) -> list[dict[str, Any]]:
        path = self._path(project_path)
        bounded = max(1, min(int(limit), 100))
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM project_profile_events WHERE project_path = ? "
                "ORDER BY created_at DESC, event_id DESC LIMIT ?",
                (path, bounded),
            ).fetchall()
        return [dict(row) for row in rows]

    def configured_mode_for_context(self, context: dict[str, Any] | None) -> str | None:
        """Return only an explicitly configured default for normalized context."""
        value = context or {}
        project_path = value.get("source_project_path") or value.get("project_path")
        if not project_path:
            return None
        return self.get(str(project_path))["default_mode"]

    def record_guidance_edit(
        self,
        project_path: str | Path,
        *,
        thread_id: str,
        target_path: str | Path,
        before_sha256: str | None,
        after_sha256: str,
    ) -> dict[str, Any]:
        """Persist a content-free receipt for an explicitly confirmed rule edit."""
        project = self._path(project_path)
        now = self._now()
        event = {
            "event_id": f"guidance_event_{uuid4().hex}",
            "project_path": project,
            "thread_id": str(thread_id)[:128],
            "target_path": str(Path(target_path).resolve()),
            "action": "edit_project_guidance",
            "before_sha256": before_sha256,
            "after_sha256": after_sha256,
            "created_at": now,
        }
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO project_guidance_events VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                tuple(event.values()),
            )
        return event

    def guidance_events(
        self, project_path: str | Path, *, limit: int = 20
    ) -> list[dict[str, Any]]:
        project = self._path(project_path)
        bounded = max(1, min(int(limit), 100))
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM project_guidance_events WHERE project_path = ? "
                "ORDER BY created_at DESC, event_id DESC LIMIT ?",
                (project, bounded),
            ).fetchall()
        return [dict(row) for row in rows]

    def record_guidance_versions(
        self,
        project_path: str | Path,
        *,
        thread_id: str,
        target_path: str | Path,
        versions: list[tuple[str | None, bytes | None]],
        keep: int = 100,
    ) -> None:
        """Keep bounded restorable content separately from value-free audit events."""
        project = self._path(project_path)
        target = str(Path(target_path).resolve())
        now = self._now()
        with self._connect() as connection:
            for sha256, content in versions:
                if sha256 is None or content is None:
                    continue
                connection.execute(
                    "INSERT OR IGNORE INTO project_guidance_versions "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        f"guidance_version_{uuid4().hex}",
                        project,
                        target,
                        str(thread_id)[:128],
                        sha256,
                        content,
                        now,
                    ),
                )
            connection.execute(
                "DELETE FROM project_guidance_versions WHERE version_id IN ("
                "SELECT version_id FROM project_guidance_versions "
                "WHERE target_path = ? ORDER BY created_at DESC, version_id DESC "
                "LIMIT -1 OFFSET ?)",
                (target, max(1, min(int(keep), 500))),
            )

    def guidance_versions(
        self, project_path: str | Path, target_path: str | Path, *, limit: int = 50
    ) -> list[dict[str, Any]]:
        project = self._path(project_path)
        target = str(Path(target_path).resolve())
        bounded = max(1, min(int(limit), 100))
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT version_id, project_path, target_path, thread_id, sha256, "
                "length(content) AS size, created_at FROM project_guidance_versions "
                "WHERE project_path = ? AND target_path = ? "
                "ORDER BY created_at DESC, version_id DESC LIMIT ?",
                (project, target, bounded),
            ).fetchall()
        return [dict(row) for row in rows]

    def guidance_version(
        self, project_path: str | Path, target_path: str | Path, version_id: str
    ) -> dict[str, Any] | None:
        project = self._path(project_path)
        target = str(Path(target_path).resolve())
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM project_guidance_versions WHERE version_id = ? "
                "AND project_path = ? AND target_path = ?",
                (str(version_id), project, target),
            ).fetchone()
        if row is None:
            return None
        item = dict(row)
        content = bytes(item.pop("content"))
        item["size"] = len(content)
        item["content"] = content.decode("utf-8", errors="replace")
        return item

    def delete_guidance_version(
        self, project_path: str | Path, target_path: str | Path, version_id: str
    ) -> dict[str, Any] | None:
        """Delete one scoped recovery version and audit metadata atomically."""
        project = self._path(project_path)
        target = str(Path(target_path).resolve())
        with self._connect() as connection:
            row = connection.execute(
                "SELECT sha256 FROM project_guidance_versions WHERE version_id = ? "
                "AND project_path = ? AND target_path = ?",
                (str(version_id), project, target),
            ).fetchone()
            if row is None:
                return None
            connection.execute(
                "DELETE FROM project_guidance_versions WHERE version_id = ?",
                (str(version_id),),
            )
            event = {
                "event_id": f"guidance_history_event_{uuid4().hex}",
                "project_path": project,
                "target_path": target,
                "action": "delete_guidance_version",
                "version_sha256": str(row["sha256"]),
                "deleted_count": 1,
                "created_at": self._now(),
            }
            connection.execute(
                "INSERT INTO project_guidance_history_events VALUES (?, ?, ?, ?, ?, ?, ?)",
                tuple(event.values()),
            )
        return event

    def clear_guidance_versions(
        self, project_path: str | Path, target_path: str | Path
    ) -> dict[str, Any]:
        """Delete all recovery versions for one exact rule file with one receipt."""
        project = self._path(project_path)
        target = str(Path(target_path).resolve())
        with self._connect() as connection:
            cursor = connection.execute(
                "DELETE FROM project_guidance_versions WHERE project_path = ? "
                "AND target_path = ?",
                (project, target),
            )
            event = {
                "event_id": f"guidance_history_event_{uuid4().hex}",
                "project_path": project,
                "target_path": target,
                "action": "clear_guidance_versions",
                "version_sha256": None,
                "deleted_count": cursor.rowcount,
                "created_at": self._now(),
            }
            connection.execute(
                "INSERT INTO project_guidance_history_events VALUES (?, ?, ?, ?, ?, ?, ?)",
                tuple(event.values()),
            )
        return event

    def guidance_history_events(
        self, project_path: str | Path, target_path: str | Path, *, limit: int = 20
    ) -> list[dict[str, Any]]:
        project = self._path(project_path)
        target = str(Path(target_path).resolve())
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM project_guidance_history_events WHERE project_path = ? "
                "AND target_path = ? ORDER BY created_at DESC, event_id DESC LIMIT ?",
                (project, target, max(1, min(int(limit), 100))),
            ).fetchall()
        return [dict(row) for row in rows]

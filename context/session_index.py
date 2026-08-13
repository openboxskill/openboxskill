"""Discardable SQLite summaries derived from authoritative Session JSON files."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any


class SessionSummaryIndex:
    """Maintain compact task-list rows without replacing Session JSON state."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.path = root / ".session-index.sqlite3"
        try:
            self._initialize()
        except sqlite3.DatabaseError:
            self.path.unlink(missing_ok=True)
            self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=5)
        connection.row_factory = sqlite3.Row
        return connection

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        connection = self._connect()
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def _initialize(self) -> None:
        with self._connection() as connection:
            connection.execute(
                """CREATE TABLE IF NOT EXISTS session_summaries (
                    thread_id TEXT PRIMARY KEY,
                    source_filename TEXT NOT NULL UNIQUE,
                    source_mtime_ns INTEGER NOT NULL,
                    source_size INTEGER NOT NULL,
                    updated_at TEXT,
                    pinned INTEGER NOT NULL,
                    archived INTEGER NOT NULL,
                    deleted INTEGER NOT NULL,
                    sidebar_order INTEGER,
                    search_text TEXT NOT NULL DEFAULT '',
                    projection_json TEXT NOT NULL
                )"""
            )
            columns = {
                str(row[1])
                for row in connection.execute(
                    "PRAGMA table_info(session_summaries)"
                ).fetchall()
            }
            if "search_text" not in columns:
                connection.execute(
                    "ALTER TABLE session_summaries "
                    "ADD COLUMN search_text TEXT NOT NULL DEFAULT ''"
                )
            if "sidebar_order" not in columns:
                connection.execute(
                    "ALTER TABLE session_summaries ADD COLUMN sidebar_order INTEGER"
                )
            connection.execute("DROP INDEX IF EXISTS idx_session_summary_order")
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_session_summary_order "
                "ON session_summaries(deleted, archived, pinned DESC, "
                "sidebar_order, updated_at DESC)"
            )

    @staticmethod
    def projection(data: dict[str, Any]) -> dict[str, Any]:
        messages = data.get("messages") if isinstance(data.get("messages"), list) else []
        latest_user = next(
            (
                str(message.get("content") or "")
                for message in reversed(messages)
                if isinstance(message, dict)
                and message.get("role") == "user"
                and message.get("content")
                and not message.get("goal_continuation")
                and not message.get("automation_id")
            ),
            "未命名任务",
        )
        state = data.get("state") if isinstance(data.get("state"), dict) else {}
        metadata = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
        return {
            "thread_id": str(data.get("thread_id") or ""),
            "state": {
                key: state.get(key)
                for key in ("task_type", "agent", "project_context")
                if key in state
            },
            "metadata": metadata,
            "updated_at": data.get("updated_at"),
            "message_count": len(messages),
            "latest_user": latest_user[:500],
        }

    @staticmethod
    def search_text(projection: dict[str, Any]) -> str:
        state = projection.get("state") if isinstance(projection.get("state"), dict) else {}
        metadata = (
            projection.get("metadata")
            if isinstance(projection.get("metadata"), dict)
            else {}
        )
        project = (
            state.get("project_context")
            if isinstance(state.get("project_context"), dict)
            else {}
        )
        values = (
            projection.get("thread_id"),
            projection.get("latest_user"),
            metadata.get("title"),
            state.get("agent"),
            state.get("task_type"),
            project.get("project_name"),
            project.get("project_path"),
        )
        return " ".join(str(value) for value in values if value).casefold()[:4_000]

    def upsert(self, source: Path, data: dict[str, Any]) -> None:
        thread_id = str(data.get("thread_id") or "")
        if not thread_id:
            return
        stat = source.stat()
        metadata = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
        projection = self.projection(data)
        search_text = self.search_text(projection)
        with self._connection() as connection:
            connection.execute(
                """INSERT INTO session_summaries (
                    thread_id, source_filename, source_mtime_ns, source_size,
                    updated_at, pinned, archived, deleted, search_text, projection_json
                    , sidebar_order
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(thread_id) DO UPDATE SET
                    source_filename = excluded.source_filename,
                    source_mtime_ns = excluded.source_mtime_ns,
                    source_size = excluded.source_size,
                    updated_at = excluded.updated_at,
                    pinned = excluded.pinned,
                    archived = excluded.archived,
                    deleted = excluded.deleted,
                    sidebar_order = excluded.sidebar_order,
                    search_text = excluded.search_text,
                    projection_json = excluded.projection_json""",
                (
                    thread_id,
                    source.name,
                    stat.st_mtime_ns,
                    stat.st_size,
                    data.get("updated_at"),
                    int(bool(metadata.get("pinned"))),
                    int(bool(metadata.get("archived"))),
                    int(bool(metadata.get("deleted"))),
                    search_text,
                    json.dumps(projection, ensure_ascii=False, separators=(",", ":")),
                    metadata.get("sidebar_order"),
                ),
            )

    def reconcile(self) -> None:
        files = {path.name: path for path in self.root.glob("*.json")}
        with self._connection() as connection:
            indexed = {
                str(row["source_filename"]): (
                    int(row["source_mtime_ns"]),
                    int(row["source_size"]),
                    bool(row["search_text"]),
                )
                for row in connection.execute(
                    "SELECT source_filename, source_mtime_ns, source_size, search_text "
                    "FROM session_summaries"
                )
            }
        for filename, path in files.items():
            stat = path.stat()
            if indexed.get(filename) == (stat.st_mtime_ns, stat.st_size, True):
                continue
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError, TypeError):
                self.remove_filename(filename)
                continue
            if isinstance(data, dict):
                self.upsert(path, data)
        missing = set(indexed) - set(files)
        if missing:
            with self._connection() as connection:
                connection.executemany(
                    "DELETE FROM session_summaries WHERE source_filename = ?",
                    ((filename,) for filename in missing),
                )

    def remove_filename(self, filename: str) -> None:
        with self._connection() as connection:
            connection.execute(
                "DELETE FROM session_summaries WHERE source_filename = ?",
                (filename,),
            )

    def list(
        self,
        *,
        include_archived: bool = False,
        archived_only: bool = False,
        query: str = "",
    ) -> list[dict[str, Any]]:
        if archived_only:
            predicate = "deleted = 0 AND archived = 1"
        elif include_archived:
            predicate = "deleted = 0"
        else:
            predicate = "deleted = 0 AND archived = 0"
        terms = [term for term in query.casefold().split() if term]
        parameters: list[str] = []
        for term in terms:
            escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            predicate += " AND search_text LIKE ? ESCAPE '\\'"
            parameters.append(f"%{escaped}%")
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT projection_json FROM session_summaries "
                f"WHERE {predicate} "
                "ORDER BY pinned DESC, "
                "CASE WHEN sidebar_order IS NULL THEN 0 ELSE 1 END ASC, "
                "sidebar_order ASC, updated_at DESC, thread_id ASC",
                parameters,
            ).fetchall()
        results: list[dict[str, Any]] = []
        for row in rows:
            try:
                value = json.loads(row["projection_json"])
            except (json.JSONDecodeError, TypeError):
                continue
            if isinstance(value, dict):
                results.append(value)
        return results

    def deleted_thread_ids(self) -> set[str]:
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT thread_id FROM session_summaries WHERE deleted = 1"
            ).fetchall()
        return {str(row["thread_id"]) for row in rows}

    def known_thread_ids(self) -> set[str]:
        with self._connection() as connection:
            rows = connection.execute("SELECT thread_id FROM session_summaries").fetchall()
        return {str(row["thread_id"]) for row in rows}

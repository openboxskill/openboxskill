"""Durable, value-free lifecycle records for interrupted approvals."""

from __future__ import annotations

import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

ApprovalStatus = Literal[
    "pending", "approved", "denied", "timeout", "cancelled",
    "interrupted", "resume_requested",
]


@dataclass(frozen=True, slots=True)
class DurableApproval:
    """Safe approval metadata that may survive a process restart."""

    approval_id: str
    run_id: str
    thread_id: str
    tool_call_id: str
    tool_name: str
    risk_level: str
    kind: str
    summary: str
    status: ApprovalStatus
    created_at: float
    expires_at: float
    updated_at: float


class ApprovalStore:
    """SQLite approval index that deliberately excludes arguments and messages."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._connection = sqlite3.connect(self.path, check_same_thread=False)
        self._connection.row_factory = sqlite3.Row
        with self._connection:
            self._connection.execute(
                """
                CREATE TABLE IF NOT EXISTS approvals (
                    approval_id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL,
                    thread_id TEXT NOT NULL,
                    tool_call_id TEXT NOT NULL,
                    tool_name TEXT NOT NULL,
                    risk_level TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    expires_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                )
                """
            )
            self._connection.execute(
                "CREATE INDEX IF NOT EXISTS approvals_run_status_idx "
                "ON approvals(run_id, status, updated_at)"
            )

    def recover_orphaned(self) -> int:
        """Turn approvals left pending by an earlier process into interruptions."""
        return self._replace_status("pending", "interrupted")

    def record_pending(self, request: Any) -> None:
        """Persist only explicitly allowlisted, value-free request fields."""
        now = time.time()
        values = (
            str(request.approval_id),
            str(request.run_id),
            str(getattr(request, "thread_id", "")),
            str(request.tool_call_id),
            str(request.tool_name),
            str(request.risk_level),
            str(getattr(request, "kind", "risk")),
            str(request.summary),
            "pending",
            float(request.created_at),
            float(request.expires_at),
            now,
        )
        with self._lock, self._connection:
            self._connection.execute(
                """
                INSERT INTO approvals (
                    approval_id, run_id, thread_id, tool_call_id, tool_name,
                    risk_level, kind, summary, status, created_at, expires_at,
                    updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(approval_id) DO NOTHING
                """,
                values,
            )

    def set_status(
        self,
        approval_id: str,
        status: ApprovalStatus,
        *,
        expected: tuple[ApprovalStatus, ...] | None = None,
    ) -> bool:
        """Atomically transition one approval, optionally from allowed states."""
        query = "UPDATE approvals SET status = ?, updated_at = ? WHERE approval_id = ?"
        values: list[object] = [status, time.time(), approval_id]
        if expected:
            placeholders = ",".join("?" for _ in expected)
            query += f" AND status IN ({placeholders})"
            values.extend(expected)
        with self._lock, self._connection:
            cursor = self._connection.execute(query, values)
            return cursor.rowcount == 1

    def interrupt_pending(self, run_id: str | None = None) -> int:
        """Mark live approvals as interrupted without granting anything."""
        if run_id is None:
            return self._replace_status("pending", "interrupted")
        with self._lock, self._connection:
            cursor = self._connection.execute(
                "UPDATE approvals SET status = 'interrupted', updated_at = ? "
                "WHERE status = 'pending' AND run_id = ?",
                (time.time(), run_id),
            )
            return cursor.rowcount

    def get(self, approval_id: str) -> DurableApproval | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT * FROM approvals WHERE approval_id = ?",
                (approval_id,),
            ).fetchone()
        return self._from_row(row) if row is not None else None

    def list_interrupted(self, run_id: str | None = None) -> list[DurableApproval]:
        query = "SELECT * FROM approvals WHERE status = 'interrupted'"
        values: tuple[str, ...] = ()
        if run_id is not None:
            query += " AND run_id = ?"
            values = (run_id,)
        query += " ORDER BY created_at"
        with self._lock:
            rows = self._connection.execute(query, values).fetchall()
        return [self._from_row(row) for row in rows]

    def close(self) -> None:
        with self._lock:
            self._connection.close()

    def _replace_status(self, before: ApprovalStatus, after: ApprovalStatus) -> int:
        with self._lock, self._connection:
            cursor = self._connection.execute(
                "UPDATE approvals SET status = ?, updated_at = ? WHERE status = ?",
                (after, time.time(), before),
            )
            return cursor.rowcount

    @staticmethod
    def _from_row(row: sqlite3.Row) -> DurableApproval:
        return DurableApproval(**dict(row))

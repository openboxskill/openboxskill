"""Durable SQLite ledger for at-most-once side-effect execution."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Literal

from core.safety.trust import redact_data, redact_text

ActionStatus = Literal["prepared", "started", "succeeded", "failed", "unknown"]


class ActionLedger:
    """Persist action identity and lifecycle independently of graph checkpoints."""

    def __init__(self, path: str | Path, *, enabled: bool = True) -> None:
        self.path = Path(path)
        self.enabled = enabled
        self._lock = threading.RLock()
        self._connection: sqlite3.Connection | None = None
        if enabled:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._connection = sqlite3.connect(
                self.path,
                timeout=30,
                check_same_thread=False,
            )
            self._connection.row_factory = sqlite3.Row
            journal_mode = self._connection.execute(
                "PRAGMA journal_mode"
            ).fetchone()[0]
            if str(journal_mode).casefold() != "wal":
                self._connection.execute("PRAGMA journal_mode=WAL")
            self._connection.execute("PRAGMA synchronous=FULL")
            self._migrate()

    def _migrate(self) -> None:
        connection = self._require_connection()
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS actions (
                action_id TEXT PRIMARY KEY,
                idempotency_key TEXT NOT NULL UNIQUE,
                run_id TEXT NOT NULL,
                tool_call_id TEXT NOT NULL,
                tool_name TEXT NOT NULL,
                arguments_hash TEXT NOT NULL,
                arguments_json TEXT NOT NULL,
                risk_level TEXT NOT NULL,
                effect_type TEXT NOT NULL,
                status TEXT NOT NULL,
                approval_status TEXT NOT NULL,
                grant_json TEXT NOT NULL,
                result_json TEXT,
                error TEXT,
                prepared_at REAL NOT NULL,
                started_at REAL,
                finished_at REAL,
                updated_at REAL NOT NULL
            )
            """
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_actions_run ON actions(run_id, updated_at)"
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_actions_status ON actions(status, updated_at)"
        )
        connection.commit()

    @staticmethod
    def identity(
        run_id: str,
        tool_call_id: str,
        tool_name: str,
        arguments: dict[str, Any],
    ) -> tuple[str, str, str]:
        arguments_json = json.dumps(
            arguments,
            ensure_ascii=True,
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        )
        arguments_hash = hashlib.sha256(arguments_json.encode()).hexdigest()
        source = f"{run_id}\0{tool_call_id}\0{tool_name}\0{arguments_hash}"
        digest = hashlib.sha256(source.encode()).hexdigest()
        return f"action_{digest[:32]}", f"idem_{digest}", arguments_hash

    def prepare(
        self,
        *,
        run_id: str,
        tool_call_id: str,
        tool_name: str,
        arguments: dict[str, Any],
        risk_level: str,
        effect_type: str,
        grant: dict[str, Any],
    ) -> dict[str, Any]:
        action_id, idempotency_key, arguments_hash = self.identity(
            run_id,
            tool_call_id,
            tool_name,
            arguments,
        )
        if not self.enabled:
            return {
                "action_id": action_id,
                "idempotency_key": idempotency_key,
                "status": "prepared",
            }
        now = time.time()
        arguments_json = json.dumps(
            redact_data(arguments),
            ensure_ascii=True,
            sort_keys=True,
            default=str,
        )
        grant_json = json.dumps(
            redact_data(grant),
            ensure_ascii=True,
            sort_keys=True,
            default=str,
        )
        with self._lock:
            connection = self._require_connection()
            connection.execute(
                """
                INSERT OR IGNORE INTO actions (
                    action_id, idempotency_key, run_id, tool_call_id, tool_name,
                    arguments_hash, arguments_json, risk_level, effect_type,
                    status, approval_status, grant_json, prepared_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'prepared', 'pending', ?, ?, ?)
                """,
                (
                    action_id,
                    idempotency_key,
                    run_id,
                    tool_call_id,
                    tool_name,
                    arguments_hash,
                    arguments_json,
                    risk_level,
                    effect_type,
                    grant_json,
                    now,
                    now,
                ),
            )
            connection.commit()
        return self.get(action_id) or {}

    def set_approval(self, action_id: str, decision: str) -> None:
        self._update(action_id, approval_status=decision)

    def start(self, action_id: str) -> bool:
        if not self.enabled:
            return True
        now = time.time()
        with self._lock:
            connection = self._require_connection()
            cursor = connection.execute(
                """
                UPDATE actions
                SET status='started', started_at=?, updated_at=?
                WHERE action_id=? AND status='prepared'
                """,
                (now, now, action_id),
            )
            connection.commit()
            return cursor.rowcount == 1

    def succeed(self, action_id: str, result: dict[str, Any]) -> None:
        self._finish(action_id, "succeeded", result=result)

    def fail(self, action_id: str, error: str, result: dict[str, Any] | None = None) -> None:
        self._finish(action_id, "failed", result=result, error=error)

    def mark_unknown(self, action_id: str, error: str) -> None:
        self._finish(action_id, "unknown", error=error)

    def reconcile_interrupted(self) -> int:
        """Mark unobserved started actions unknown; never replay them automatically."""
        if not self.enabled:
            return 0
        now = time.time()
        with self._lock:
            connection = self._require_connection()
            cursor = connection.execute(
                """
                UPDATE actions
                SET status='unknown',
                    error='process interrupted after side effect may have started',
                    finished_at=?,
                    updated_at=?
                WHERE status='started'
                """,
                (now, now),
            )
            connection.commit()
            return cursor.rowcount

    def get(self, action_id: str) -> dict[str, Any] | None:
        if not self.enabled:
            return None
        with self._lock:
            row = self._require_connection().execute(
                "SELECT * FROM actions WHERE action_id=?",
                (action_id,),
            ).fetchone()
        if row is None:
            return None
        result = dict(row)
        for key in ("arguments_json", "grant_json", "result_json"):
            if result.get(key):
                result[key.removesuffix("_json")] = json.loads(result[key])
        return result

    def close(self) -> None:
        with self._lock:
            if self._connection is not None:
                self._connection.close()
                self._connection = None

    def _finish(
        self,
        action_id: str,
        status: Literal["succeeded", "failed", "unknown"],
        *,
        result: dict[str, Any] | None = None,
        error: str | None = None,
    ) -> None:
        if not self.enabled:
            return
        now = time.time()
        result_json = (
            json.dumps(
                redact_data(result),
                ensure_ascii=True,
                sort_keys=True,
                default=str,
            )
            if result is not None
            else None
        )
        with self._lock:
            connection = self._require_connection()
            connection.execute(
                """
                UPDATE actions
                SET status=?, result_json=?, error=?, finished_at=?, updated_at=?
                WHERE action_id=?
                """,
                (
                    status,
                    result_json,
                    redact_text(error) if error else None,
                    now,
                    now,
                    action_id,
                ),
            )
            connection.commit()

    def _update(self, action_id: str, **fields: Any) -> None:
        if not self.enabled or not fields:
            return
        fields["updated_at"] = time.time()
        columns = ", ".join(f"{name}=?" for name in fields)
        with self._lock:
            connection = self._require_connection()
            connection.execute(
                f"UPDATE actions SET {columns} WHERE action_id=?",
                (*fields.values(), action_id),
            )
            connection.commit()

    def _require_connection(self) -> sqlite3.Connection:
        if self._connection is None:
            raise RuntimeError("ActionLedger is closed or disabled")
        return self._connection

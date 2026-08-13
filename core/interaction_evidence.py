"""Durable, content-minimizing evidence for browser/computer interactions."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from threading import RLock
from typing import Any
from uuid import uuid4

from core.safety.trust import redact_data, redact_text
from tools.interaction import InteractionSpec


class InteractionEvidenceStore:
    def __init__(self, database: str | Path) -> None:
        self.database = Path(database)
        self.database.parent.mkdir(parents=True, exist_ok=True)
        self._lock = RLock()
        self._connection = sqlite3.connect(self.database, check_same_thread=False)
        self._connection.row_factory = sqlite3.Row
        with self._connection:
            self._connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS interaction_evidence (
                    evidence_id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL,
                    tool_call_id TEXT NOT NULL,
                    tool_name TEXT NOT NULL,
                    surface TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    operation TEXT NOT NULL,
                    observation_id_before TEXT,
                    action_id TEXT,
                    approval TEXT NOT NULL,
                    status TEXT NOT NULL,
                    arguments_hash TEXT NOT NULL,
                    result_hash TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS ix_interaction_run
                ON interaction_evidence(run_id, created_at, evidence_id);
                """
            )

    @staticmethod
    def _hash(value: Any) -> str:
        safe = json.dumps(
            redact_data(value), ensure_ascii=True, sort_keys=True, default=str
        )
        return hashlib.sha256(safe.encode()).hexdigest()

    def latest_observation(self, run_id: str, surface: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT * FROM interaction_evidence WHERE run_id = ? AND surface = ? "
                "AND kind = 'observe' AND status = 'succeeded' "
                "ORDER BY created_at DESC, evidence_id DESC LIMIT 1",
                (run_id, surface),
            ).fetchone()
        return None if row is None else dict(row)

    def record(
        self,
        *,
        run_id: str,
        tool_call_id: str,
        tool_name: str,
        spec: InteractionSpec,
        arguments: dict[str, Any],
        result: dict[str, Any],
        success: bool,
        approval: str,
        action_id: str | None,
        observation_id_before: str | None,
    ) -> dict[str, Any]:
        evidence_id = f"interaction_{uuid4().hex}"
        summary = (
            redact_text(str(result.get("error")))[:240]
            if result.get("error")
            else "interaction succeeded"
            if success
            else "interaction failed"
        )
        row = {
            "evidence_id": evidence_id,
            "run_id": run_id,
            "tool_call_id": tool_call_id,
            "tool_name": tool_name,
            "surface": spec.surface,
            "kind": spec.kind,
            "operation": spec.operation[:120],
            "observation_id_before": observation_id_before,
            "action_id": action_id,
            "approval": approval[:30],
            "status": "succeeded" if success else "failed",
            "arguments_hash": self._hash(arguments),
            "result_hash": self._hash(result),
            "summary": summary,
            "created_at": datetime.now(UTC).isoformat(),
        }
        with self._lock, self._connection:
            self._connection.execute(
                "INSERT INTO interaction_evidence VALUES "
                "(:evidence_id, :run_id, :tool_call_id, :tool_name, :surface, :kind, "
                ":operation, :observation_id_before, :action_id, :approval, :status, "
                ":arguments_hash, :result_hash, :summary, :created_at)",
                row,
            )
        return row

    def list(self, *, run_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._connection.execute(
                "SELECT * FROM interaction_evidence WHERE run_id = ? "
                "ORDER BY created_at, evidence_id",
                (run_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def get(self, evidence_id: str) -> dict[str, Any]:
        with self._lock:
            row = self._connection.execute(
                "SELECT * FROM interaction_evidence WHERE evidence_id = ?",
                (evidence_id,),
            ).fetchone()
        if row is None:
            raise KeyError(evidence_id)
        return dict(row)

    def close(self) -> None:
        with self._lock:
            self._connection.close()

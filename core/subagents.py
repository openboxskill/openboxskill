"""Durable child-agent lifecycle and bounded message audit."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Lock
from typing import Any
from uuid import NAMESPACE_URL, uuid5

TASK_ACTIVE_STATUSES = {"pending", "ready", "blocked"}
TASK_FAILED_STATUSES = {"incomplete", "cancelled", "blocked"}


class SubagentStore:
    """Persist child execution identity without granting it new authority."""

    def __init__(self, database: str | Path) -> None:
        self.database = Path(database)
        self.database.parent.mkdir(parents=True, exist_ok=True)
        self._lock = Lock()
        self._connection = sqlite3.connect(self.database, check_same_thread=False)
        self._connection.row_factory = sqlite3.Row
        with self._connection:
            self._connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS subagents (
                    subagent_id TEXT PRIMARY KEY,
                    logical_id TEXT NOT NULL,
                    thread_id TEXT NOT NULL,
                    parent_run_id TEXT NOT NULL,
                    agent TEXT NOT NULL,
                    task_type TEXT NOT NULL,
                    request TEXT NOT NULL,
                    authority_json TEXT NOT NULL,
                    status TEXT NOT NULL,
                    result_json TEXT NOT NULL DEFAULT '{}',
                    verification_json TEXT NOT NULL DEFAULT '{}',
                    checkpoint_json TEXT NOT NULL DEFAULT '{}',
                    checkpoint_revision INTEGER NOT NULL DEFAULT 0,
                    spawned_by TEXT,
                    spawn_kind TEXT NOT NULL DEFAULT 'planned',
                    created_at TEXT NOT NULL,
                    started_at TEXT,
                    finished_at TEXT,
                    updated_at TEXT NOT NULL,
                    UNIQUE(parent_run_id, logical_id)
                );
                CREATE INDEX IF NOT EXISTS ix_subagents_thread
                ON subagents(thread_id, created_at DESC);
                CREATE TABLE IF NOT EXISTS subagent_messages (
                    message_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    subagent_id TEXT NOT NULL,
                    direction TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    consumed_at TEXT,
                    sender_subagent_id TEXT,
                    recipient_subagent_id TEXT,
                    FOREIGN KEY(subagent_id) REFERENCES subagents(subagent_id)
                );
                CREATE TABLE IF NOT EXISTS subagent_tasks (
                    task_id TEXT PRIMARY KEY,
                    logical_task_id TEXT NOT NULL,
                    thread_id TEXT NOT NULL,
                    parent_run_id TEXT NOT NULL,
                    agent TEXT NOT NULL,
                    task_type TEXT NOT NULL,
                    request TEXT NOT NULL,
                    depends_on_json TEXT NOT NULL DEFAULT '[]',
                    authority_hash TEXT NOT NULL DEFAULT '',
                    input_hash TEXT,
                    output_hash TEXT,
                    result_preview TEXT,
                    status TEXT NOT NULL DEFAULT 'pending',
                    blocked_reason_json TEXT,
                    revision INTEGER NOT NULL DEFAULT 1,
                    lease_owner TEXT,
                    lease_expires_at TEXT,
                    evidence_log_json TEXT NOT NULL DEFAULT '[]',
                    origin TEXT NOT NULL DEFAULT 'local',
                    content_hash TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(thread_id, logical_task_id)
                );
                CREATE INDEX IF NOT EXISTS ix_subagent_tasks_thread
                ON subagent_tasks(thread_id, status);
                """
            )
            subagent_columns = {
                str(row["name"])
                for row in self._connection.execute("PRAGMA table_info(subagents)")
            }
            for name, definition in {
                "checkpoint_json": "TEXT NOT NULL DEFAULT '{}'",
                "checkpoint_revision": "INTEGER NOT NULL DEFAULT 0",
                "spawned_by": "TEXT",
                "spawn_kind": "TEXT NOT NULL DEFAULT 'planned'",
            }.items():
                if name not in subagent_columns:
                    self._connection.execute(
                        f"ALTER TABLE subagents ADD COLUMN {name} {definition}"
                    )
            message_columns = {
                str(row["name"])
                for row in self._connection.execute(
                    "PRAGMA table_info(subagent_messages)"
                )
            }
            if "consumed_at" not in message_columns:
                self._connection.execute(
                    "ALTER TABLE subagent_messages ADD COLUMN consumed_at TEXT"
                )
            for name in ("sender_subagent_id", "recipient_subagent_id"):
                if name not in message_columns:
                    self._connection.execute(
                        f"ALTER TABLE subagent_messages ADD COLUMN {name} TEXT"
                    )
            self._connection.execute(
                "UPDATE subagents SET status = 'interrupted', updated_at = ? "
                "WHERE status IN ('running', 'pause_requested', 'paused', 'cancelling')",
                (self._now(),),
            )

    @staticmethod
    def _now() -> str:
        return datetime.now(UTC).isoformat()

    @staticmethod
    def _json(value: Any) -> str:
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))

    @staticmethod
    def _decode(row: sqlite3.Row) -> dict[str, Any]:
        value = dict(row)
        for field in (
            "authority_json", "result_json", "verification_json", "checkpoint_json"
        ):
            value[field.removesuffix("_json")] = json.loads(value.pop(field))
        return value

    def create(
        self,
        *,
        logical_id: str,
        thread_id: str,
        parent_run_id: str,
        agent: str,
        task_type: str,
        request: str,
        authority: dict[str, Any],
        spawned_by: str | None = None,
        spawn_kind: str = "planned",
    ) -> dict[str, Any]:
        subagent_id = str(
            uuid5(NAMESPACE_URL, f"bigbox:{parent_run_id}:subagent:{logical_id}")
        )
        now = self._now()
        with self._lock, self._connection:
            self._connection.execute(
                """
                INSERT OR IGNORE INTO subagents (
                    subagent_id, logical_id, thread_id, parent_run_id, agent,
                    task_type, request, authority_json, status, spawned_by, spawn_kind,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?, ?)
                """,
                (
                    subagent_id,
                    logical_id,
                    thread_id,
                    parent_run_id,
                    agent,
                    task_type,
                    request[:20_000],
                    self._json(authority),
                    spawned_by,
                    spawn_kind,
                    now,
                    now,
                ),
            )
        return self.get(subagent_id)

    def spawn_dynamic(
        self,
        *,
        thread_id: str,
        parent_run_id: str,
        sender_subagent_id: str | None,
        agent: str,
        task_type: str,
        request: str,
        authority: dict[str, Any],
        max_per_run: int,
    ) -> dict[str, Any]:
        """Atomically add an idempotent child inside the parent's authority."""
        normalized = request.strip()
        if not normalized or len(normalized) > 20_000:
            raise ValueError("Dynamic subagent request must contain 1 to 20000 characters")
        if agent not in set(authority.get("allowed_agents") or []):
            raise PermissionError("Agent is outside the inherited authority")
        digest = hashlib.sha256(
            f"{sender_subagent_id or 'parent'}\0{agent}\0{task_type}\0{normalized}".encode()
        ).hexdigest()[:16]
        logical_id = f"dynamic-{digest}"
        with self._lock, self._connection:
            existing = self._connection.execute(
                "SELECT subagent_id FROM subagents WHERE parent_run_id = ? AND logical_id = ?",
                (parent_run_id, logical_id),
            ).fetchone()
            if existing is not None:
                return self.get_unlocked(existing["subagent_id"])
            count = self._connection.execute(
                "SELECT COUNT(*) FROM subagents WHERE parent_run_id = ?",
                (parent_run_id,),
            ).fetchone()[0]
            if count >= max(1, min(max_per_run, 20)):
                raise RuntimeError("Subagent per-run limit reached")
            subagent_id = str(
                uuid5(NAMESPACE_URL, f"bigbox:{parent_run_id}:subagent:{logical_id}")
            )
            now = self._now()
            self._connection.execute(
                "INSERT INTO subagents (subagent_id, logical_id, thread_id, parent_run_id, "
                "agent, task_type, request, authority_json, status, spawned_by, spawn_kind, "
                "created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, "
                "'dynamic', ?, ?)",
                (
                    subagent_id, logical_id, thread_id, parent_run_id, agent, task_type,
                    normalized, self._json(authority), sender_subagent_id, now, now,
                ),
            )
        return self.get(subagent_id)

    def save_checkpoint(
        self,
        subagent_id: str,
        checkpoint: dict[str, Any],
        *,
        expected_revision: int | None = None,
    ) -> dict[str, Any]:
        bounded = self._json(checkpoint)
        if len(bounded) > 40_000:
            raise ValueError("Subagent checkpoint exceeds 40000 characters")
        now = self._now()
        with self._lock, self._connection:
            row = self._require(subagent_id)
            revision = int(row["checkpoint_revision"])
            if expected_revision is not None and revision != expected_revision:
                raise RuntimeError("Subagent checkpoint revision conflict")
            self._connection.execute(
                "UPDATE subagents SET checkpoint_json = ?, checkpoint_revision = ?, "
                "updated_at = ? WHERE subagent_id = ?",
                (bounded, revision + 1, now, subagent_id),
            )
        return self.get(subagent_id)

    def send_peer_message(
        self,
        sender_subagent_id: str,
        recipient_subagent_id: str,
        text: str,
    ) -> dict[str, Any]:
        normalized = text.strip()
        if not normalized or len(normalized) > 4_000:
            raise ValueError("Peer message must contain 1 to 4000 characters")
        now = self._now()
        with self._lock, self._connection:
            sender = self._require(sender_subagent_id)
            recipient = self._require(recipient_subagent_id)
            if sender["parent_run_id"] != recipient["parent_run_id"]:
                raise PermissionError("Subagents belong to different parent runs")
            if recipient["status"] in {"complete", "incomplete", "cancelled"}:
                raise RuntimeError("Recipient subagent is already terminal")
            payload = {"text": normalized}
            cursor = self._connection.execute(
                "INSERT INTO subagent_messages (subagent_id, direction, kind, payload_json, "
                "created_at, sender_subagent_id, recipient_subagent_id) "
                "VALUES (?, 'peer_to_peer', 'peer_message', ?, ?, ?, ?)",
                (
                    recipient_subagent_id, self._json(payload), now,
                    sender_subagent_id, recipient_subagent_id,
                ),
            )
        return {
            "message_id": cursor.lastrowid,
            "sender_subagent_id": sender_subagent_id,
            "recipient_subagent_id": recipient_subagent_id,
            "payload": payload,
            "created_at": now,
            "consumed_at": None,
        }

    def consume_inbox(self, subagent_id: str, *, limit: int = 20) -> list[dict[str, Any]]:
        """Consume parent instructions and peer messages in one FIFO mailbox."""
        now = self._now()
        with self._lock, self._connection:
            rows = self._connection.execute(
                "SELECT * FROM subagent_messages WHERE subagent_id = ? AND consumed_at IS NULL "
                "AND ((direction = 'parent_to_child' AND kind = 'instruction') OR "
                "(direction = 'peer_to_peer' AND kind = 'peer_message')) "
                "ORDER BY message_id LIMIT ?",
                (subagent_id, max(1, min(limit, 20))),
            ).fetchall()
            if rows:
                placeholders = ",".join("?" for _ in rows)
                self._connection.execute(
                    f"UPDATE subagent_messages SET consumed_at = ? WHERE message_id IN "
                    f"({placeholders}) AND consumed_at IS NULL",
                    (now, *(row["message_id"] for row in rows)),
                )
        return [
            {**dict(row), "payload": json.loads(row["payload_json"]), "consumed_at": now}
            for row in rows
        ]

    def start(self, subagent_id: str) -> dict[str, Any]:
        now = self._now()
        with self._lock, self._connection:
            cursor = self._connection.execute(
                "UPDATE subagents SET status = 'running', started_at = COALESCE(started_at, ?), "
                "finished_at = NULL, updated_at = ? WHERE subagent_id = ? "
                "AND status IN ('pending', 'interrupted')",
                (now, now, subagent_id),
            )
        if cursor.rowcount != 1:
            current = self.get(subagent_id)
            if current["status"] != "running":
                raise RuntimeError(f"Cannot start subagent in {current['status']} state")
        return self.get(subagent_id)

    def finish(
        self,
        subagent_id: str,
        *,
        status: str,
        result: dict[str, Any],
        verification: dict[str, Any],
    ) -> dict[str, Any]:
        normalized = "complete" if status == "complete" else "incomplete"
        now = self._now()
        with self._lock, self._connection:
            cursor = self._connection.execute(
                "UPDATE subagents SET status = ?, result_json = ?, verification_json = ?, "
                "finished_at = ?, updated_at = ? WHERE subagent_id = ? AND status = 'running'",
                (
                    normalized,
                    self._json(result),
                    self._json(verification),
                    now,
                    now,
                    subagent_id,
                ),
            )
        if cursor.rowcount != 1:
            raise RuntimeError("Only a running subagent can finish")
        return self.get(subagent_id)

    def finish_if_no_pending_instructions(
        self,
        subagent_id: str,
        *,
        status: str,
        result: dict[str, Any],
        verification: dict[str, Any],
    ) -> dict[str, Any] | None:
        """Finish atomically, or keep running when a new instruction won the race."""
        normalized = "complete" if status == "complete" else "incomplete"
        now = self._now()
        with self._lock, self._connection:
            row = self._require(subagent_id)
            if row["status"] != "running":
                raise RuntimeError(f"Cannot finish subagent in {row['status']} state")
            pending = self._connection.execute(
                "SELECT 1 FROM subagent_messages WHERE subagent_id = ? "
                "AND ((direction = 'parent_to_child' AND kind = 'instruction') OR "
                "(direction = 'peer_to_peer' AND kind = 'peer_message')) "
                "AND consumed_at IS NULL LIMIT 1",
                (subagent_id,),
            ).fetchone()
            if pending is not None:
                return None
            self._connection.execute(
                "UPDATE subagents SET status = ?, result_json = ?, "
                "verification_json = ?, finished_at = ?, updated_at = ? "
                "WHERE subagent_id = ? AND status = 'running'",
                (
                    normalized,
                    self._json(result),
                    self._json(verification),
                    now,
                    now,
                    subagent_id,
                ),
            )
        return self.get(subagent_id)

    def request_pause(self, subagent_id: str) -> dict[str, Any]:
        """Persist a pause intent that becomes paused only at a safe boundary."""
        now = self._now()
        with self._lock, self._connection:
            row = self._require(subagent_id)
            if row["status"] in {"pause_requested", "paused"}:
                return self._decode(row)
            if row["status"] != "running":
                raise RuntimeError(f"Cannot pause subagent in {row['status']} state")
            self._connection.execute(
                "UPDATE subagents SET status = 'pause_requested', updated_at = ? "
                "WHERE subagent_id = ? AND status = 'running'",
                (now, subagent_id),
            )
        return self.get(subagent_id)

    def acknowledge_pause(self, subagent_id: str) -> bool:
        """Confirm that execution reached the pause boundary."""
        now = self._now()
        with self._lock, self._connection:
            cursor = self._connection.execute(
                "UPDATE subagents SET status = 'paused', updated_at = ? "
                "WHERE subagent_id = ? AND status = 'pause_requested'",
                (now, subagent_id),
            )
        return cursor.rowcount == 1

    def resume(self, subagent_id: str) -> dict[str, Any]:
        now = self._now()
        with self._lock, self._connection:
            row = self._require(subagent_id)
            if row["status"] == "running":
                return self._decode(row)
            if row["status"] not in {"pause_requested", "paused"}:
                raise RuntimeError(f"Cannot resume subagent in {row['status']} state")
            self._connection.execute(
                "UPDATE subagents SET status = 'running', updated_at = ? "
                "WHERE subagent_id = ?",
                (now, subagent_id),
            )
        return self.get(subagent_id)

    def request_cancel(self, subagent_id: str) -> dict[str, Any]:
        """Persist cancellation before signalling the process-local task."""
        now = self._now()
        terminal = {"complete", "incomplete", "cancelled"}
        with self._lock, self._connection:
            row = self._require(subagent_id)
            if row["status"] in terminal | {"cancelling"}:
                return self._decode(row)
            next_status = (
                "cancelled"
                if row["status"] in {"pending", "interrupted"}
                else "cancelling"
            )
            self._connection.execute(
                "UPDATE subagents SET status = ?, finished_at = CASE WHEN ? = "
                "'cancelled' THEN ? ELSE finished_at END, updated_at = ? "
                "WHERE subagent_id = ?",
                (next_status, next_status, now, now, subagent_id),
            )
        return self.get(subagent_id)

    def finish_cancelled(self, subagent_id: str) -> dict[str, Any]:
        now = self._now()
        with self._lock, self._connection:
            cursor = self._connection.execute(
                "UPDATE subagents SET status = 'cancelled', "
                "result_json = ?, verification_json = ?, finished_at = ?, updated_at = ? "
                "WHERE subagent_id = ? AND status = 'cancelling'",
                (
                    self._json({"status": "cancelled", "result": "子任务已取消"}),
                    self._json(
                        {
                            "status": "incomplete",
                            "reason": "子任务已由用户取消",
                            "retry": False,
                        }
                    ),
                    now,
                    now,
                    subagent_id,
                ),
            )
        if cursor.rowcount != 1:
            raise RuntimeError("Only a cancelling subagent can become cancelled")
        return self.get(subagent_id)

    def add_message(
        self,
        subagent_id: str,
        *,
        direction: str,
        kind: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        now = self._now()
        bounded = self._json(payload)
        if len(bounded) > 20_000:
            bounded = self._json(
                {"truncated": True, "preview": bounded[:19_000]}
            )
        with self._lock, self._connection:
            cursor = self._connection.execute(
                "INSERT INTO subagent_messages "
                "(subagent_id, direction, kind, payload_json, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (subagent_id, direction[:30], kind[:50], bounded, now),
            )
        return {
            "message_id": cursor.lastrowid,
            "subagent_id": subagent_id,
            "direction": direction[:30],
            "kind": kind[:50],
            "payload": json.loads(bounded),
            "created_at": now,
            "consumed_at": None,
        }

    def add_instruction(self, subagent_id: str, text: str) -> dict[str, Any]:
        normalized = text.strip()
        if not normalized or len(normalized) > 4_000:
            raise ValueError("Subagent instruction must contain 1 to 4000 characters")
        now = self._now()
        payload = {"text": normalized}
        with self._lock, self._connection:
            status = self._require(subagent_id)["status"]
            if status not in {"pending", "running", "pause_requested", "paused"}:
                raise RuntimeError(f"Cannot message subagent in {status} state")
            cursor = self._connection.execute(
                "INSERT INTO subagent_messages "
                "(subagent_id, direction, kind, payload_json, created_at) "
                "VALUES (?, 'parent_to_child', 'instruction', ?, ?)",
                (subagent_id, self._json(payload), now),
            )
        return {
            "message_id": cursor.lastrowid,
            "subagent_id": subagent_id,
            "direction": "parent_to_child",
            "kind": "instruction",
            "payload": payload,
            "created_at": now,
            "consumed_at": None,
        }

    def consume_instructions(
        self,
        subagent_id: str,
        *,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        """Atomically claim pending instructions for the child's next round."""
        now = self._now()
        with self._lock, self._connection:
            rows = self._connection.execute(
                "SELECT * FROM subagent_messages WHERE subagent_id = ? "
                "AND direction = 'parent_to_child' AND kind = 'instruction' "
                "AND consumed_at IS NULL ORDER BY message_id LIMIT ?",
                (subagent_id, max(1, min(limit, 20))),
            ).fetchall()
            if rows:
                placeholders = ",".join("?" for _ in rows)
                self._connection.execute(
                    f"UPDATE subagent_messages SET consumed_at = ? "
                    f"WHERE message_id IN ({placeholders}) AND consumed_at IS NULL",
                    (now, *(row["message_id"] for row in rows)),
                )
        return [
            {
                **dict(row),
                "payload": json.loads(row["payload_json"]),
                "consumed_at": now,
            }
            for row in rows
        ]

    def get(self, subagent_id: str) -> dict[str, Any]:
        with self._lock:
            row = self._connection.execute(
                "SELECT * FROM subagents WHERE subagent_id = ?", (subagent_id,)
            ).fetchone()
        if row is None:
            raise KeyError(subagent_id)
        return self._decode(row)

    def get_unlocked(self, subagent_id: str) -> dict[str, Any]:
        row = self._require(subagent_id)
        return self._decode(row)

    def list(
        self,
        *,
        thread_id: str | None = None,
        parent_run_id: str | None = None,
    ) -> list[dict[str, Any]]:
        with self._lock:
            if parent_run_id is not None:
                rows = self._connection.execute(
                    "SELECT * FROM subagents WHERE parent_run_id = ? "
                    "ORDER BY created_at DESC",
                    (parent_run_id,),
                ).fetchall()
            elif thread_id is None:
                rows = self._connection.execute(
                    "SELECT * FROM subagents ORDER BY created_at DESC"
                ).fetchall()
            else:
                rows = self._connection.execute(
                    "SELECT * FROM subagents WHERE thread_id = ? ORDER BY created_at DESC",
                    (thread_id,),
                ).fetchall()
        return [self._decode(row) for row in rows]

    def messages(self, subagent_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._connection.execute(
                "SELECT * FROM subagent_messages WHERE subagent_id = ? "
                "ORDER BY message_id",
                (subagent_id,),
            ).fetchall()
        return [
            {
                **dict(row),
                "payload": json.loads(row["payload_json"]),
            }
            for row in rows
        ]

    def create_task(
        self,
        *,
        logical_task_id: str,
        thread_id: str,
        parent_run_id: str,
        agent: str,
        task_type: str,
        request: str,
        authority: dict[str, Any],
        depends_on: list[str] | None = None,
        input_evidence: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Add one stable DAG node; reused across turns within the same thread."""
        normalized = request.strip()
        if not normalized or len(normalized) > 20_000:
            raise ValueError("Task request must contain 1 to 20000 characters")
        if agent not in set(authority.get("allowed_agents") or []):
            raise PermissionError("Agent is outside the inherited authority")
        authority_hash = hashlib.sha256(self._json(authority).encode()).hexdigest()
        input_hash = (
            hashlib.sha256(self._json(input_evidence).encode()).hexdigest()
            if input_evidence
            else None
        )
        task_id = str(
            uuid5(NAMESPACE_URL, f"bigbox:{thread_id}:subagent-task:{logical_task_id}")
        )
        now = self._now()
        with self._lock, self._connection:
            deps = self._validate_depends_on(thread_id, logical_task_id, depends_on)
            content_hash = self._task_content_hash(agent, task_type, normalized, deps, 1)
            cursor = self._connection.execute(
                """
                INSERT OR IGNORE INTO subagent_tasks (
                    task_id, logical_task_id, thread_id, parent_run_id, agent,
                    task_type, request, depends_on_json, authority_hash, input_hash,
                    status, revision, content_hash, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', 1, ?, ?, ?)
                """,
                (
                    task_id, logical_task_id, thread_id, parent_run_id, agent,
                    task_type, normalized, self._json(deps), authority_hash, input_hash,
                    content_hash, now, now,
                ),
            )
            if cursor.rowcount == 1:
                self._refresh_thread(thread_id)
            else:
                # Cross-turn reuse keeps verified evidence only while the
                # executable meaning is unchanged.  A router/configuration
                # change must create a real revision and invalidate downstream
                # evidence instead of silently replaying an old result.
                row = self._require_task(task_id)
                meaning_changed = (
                    row["agent"] != agent
                    or row["task_type"] != task_type
                    or row["request"] != normalized
                )
                if meaning_changed and row["origin"] == "local":
                    if row["status"] == "claimed":
                        raise RuntimeError("Cannot revise a claimed subagent task")
                    rows = self._connection.execute(
                        "SELECT * FROM subagent_tasks WHERE thread_id = ?",
                        (thread_id,),
                    ).fetchall()
                    known = {item["logical_task_id"]: item for item in rows}
                    revision = int(row["revision"]) + 1
                    existing_deps = json.loads(row["depends_on_json"])
                    self._archive_task_evidence(row, now)
                    self._connection.execute(
                        "UPDATE subagent_tasks SET parent_run_id = ?, agent = ?, "
                        "task_type = ?, request = ?, authority_hash = ?, input_hash = ?, "
                        "revision = ?, status = 'pending', output_hash = NULL, "
                        "result_preview = NULL, blocked_reason_json = NULL, "
                        "lease_owner = NULL, lease_expires_at = NULL, content_hash = ?, "
                        "updated_at = ? WHERE task_id = ?",
                        (
                            parent_run_id,
                            agent,
                            task_type,
                            normalized,
                            authority_hash,
                            input_hash,
                            revision,
                            self._task_content_hash(
                                agent, task_type, normalized, existing_deps, revision
                            ),
                            now,
                            task_id,
                        ),
                    )
                    for other in rows:
                        if other["logical_task_id"] not in self._transitive_dependents(
                            known, row["logical_task_id"]
                        ) or other["status"] == "cancelled":
                            continue
                        self._archive_task_evidence(other, now)
                        self._connection.execute(
                            "UPDATE subagent_tasks SET status = 'pending', "
                            "output_hash = NULL, result_preview = NULL, "
                            "blocked_reason_json = NULL, lease_owner = NULL, "
                            "lease_expires_at = NULL, updated_at = ? WHERE task_id = ?",
                            (now, other["task_id"]),
                        )
                    self._refresh_thread(thread_id)
                else:
                    self._connection.execute(
                        "UPDATE subagent_tasks SET parent_run_id = ?, updated_at = ? "
                        "WHERE task_id = ?",
                        (parent_run_id, now, task_id),
                    )
        return self.get_task(task_id)

    def revise_task(
        self,
        thread_id: str,
        logical_task_id: str,
        *,
        request: str | None = None,
        agent: str | None = None,
        task_type: str | None = None,
        depends_on: list[str] | None = None,
    ) -> dict[str, Any]:
        """New revision for a changed goal; invalidates affected downstream nodes."""
        now = self._now()
        with self._lock, self._connection:
            rows = self._connection.execute(
                "SELECT * FROM subagent_tasks WHERE thread_id = ?", (thread_id,)
            ).fetchall()
            known = {row["logical_task_id"]: row for row in rows}
            row = known.get(logical_task_id)
            if row is None:
                raise KeyError(logical_task_id)
            new_request = row["request"] if request is None else request.strip()
            if not new_request or len(new_request) > 20_000:
                raise ValueError("Task request must contain 1 to 20000 characters")
            new_agent = row["agent"] if agent is None else agent
            new_task_type = row["task_type"] if task_type is None else task_type
            new_deps = (
                json.loads(row["depends_on_json"])
                if depends_on is None
                else self._validate_depends_on(thread_id, logical_task_id, depends_on)
            )
            revision = int(row["revision"]) + 1
            content_hash = self._task_content_hash(
                new_agent, new_task_type, new_request, new_deps, revision
            )
            self._archive_task_evidence(row, now)
            self._connection.execute(
                "UPDATE subagent_tasks SET request = ?, agent = ?, task_type = ?, "
                "depends_on_json = ?, revision = ?, status = 'pending', "
                "output_hash = NULL, result_preview = NULL, blocked_reason_json = NULL, "
                "lease_owner = NULL, lease_expires_at = NULL, content_hash = ?, "
                "updated_at = ? WHERE task_id = ?",
                (
                    new_request, new_agent, new_task_type, self._json(new_deps),
                    revision, content_hash, now, row["task_id"],
                ),
            )
            dependents = self._transitive_dependents(known, logical_task_id)
            for other in rows:
                if other["logical_task_id"] in dependents and other["status"] != "cancelled":
                    self._archive_task_evidence(other, now)
                    self._connection.execute(
                        "UPDATE subagent_tasks SET status = 'pending', output_hash = NULL, "
                        "result_preview = NULL, blocked_reason_json = NULL, "
                        "lease_owner = NULL, lease_expires_at = NULL, updated_at = ? "
                        "WHERE task_id = ?",
                        (now, other["task_id"]),
                    )
            self._refresh_thread(thread_id)
        return self.get_task(row["task_id"])

    def claim_task(
        self,
        task_id: str,
        *,
        owner: str,
        lease_seconds: int = 60,
    ) -> dict[str, Any] | None:
        """Atomically claim one ready node or renew the same logical owner."""
        now = datetime.now(UTC)
        expires = (now + timedelta(seconds=max(1, min(lease_seconds, 3600)))).isoformat()
        with self._lock, self._connection:
            cursor = self._connection.execute(
                "UPDATE subagent_tasks SET status = 'claimed', lease_owner = ?, "
                "lease_expires_at = ?, updated_at = ? WHERE task_id = ? AND "
                "(status = 'ready' OR (status = 'claimed' AND lease_owner = ?))",
                (owner[:200], expires, now.isoformat(), task_id, owner[:200]),
            )
            if cursor.rowcount != 1:
                return None
        return self.get_task(task_id)

    def complete_task(
        self,
        task_id: str,
        *,
        owner: str,
        status: str = "complete",
        output_evidence: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Finish a claimed node once; a verified recovery never completes twice."""
        normalized = "complete" if status == "complete" else "incomplete"
        evidence = output_evidence or {}
        output_hash = (
            hashlib.sha256(self._json(evidence).encode()).hexdigest() if evidence else None
        )
        summary = evidence.get("summary")
        preview = summary[:1_000] if isinstance(summary, str) else None
        now = self._now()
        with self._lock, self._connection:
            row = self._require_task(task_id)
            if row["status"] in {"complete", "incomplete"}:
                return self._decode_task(row)
            cursor = self._connection.execute(
                "UPDATE subagent_tasks SET status = ?, output_hash = ?, result_preview = ?, "
                "lease_owner = NULL, lease_expires_at = NULL, updated_at = ? "
                "WHERE task_id = ? AND status = 'claimed' AND lease_owner = ?",
                (normalized, output_hash, preview, now, task_id, owner),
            )
            if cursor.rowcount != 1:
                raise RuntimeError("Only the lease owner can finish a claimed task")
            self._refresh_thread(row["thread_id"])
        return self.get_task(task_id)

    def cancel_task(self, task_id: str) -> dict[str, Any]:
        """Cancel one node; dependents become blocked, unrelated branches stay."""
        now = self._now()
        with self._lock, self._connection:
            row = self._require_task(task_id)
            if row["status"] in {"complete", "incomplete", "cancelled"}:
                return self._decode_task(row)
            self._connection.execute(
                "UPDATE subagent_tasks SET status = 'cancelled', lease_owner = NULL, "
                "lease_expires_at = NULL, updated_at = ? WHERE task_id = ?",
                (now, task_id),
            )
            self._refresh_thread(row["thread_id"])
        return self.get_task(task_id)

    def recover_expired_leases(self, thread_id: str | None = None) -> int:
        """Idempotently return crashed claims to the ready pool."""
        now = self._now()
        with self._lock, self._connection:
            if thread_id is None:
                cursor = self._connection.execute(
                    "UPDATE subagent_tasks SET status = 'ready', lease_owner = NULL, "
                    "lease_expires_at = NULL, updated_at = ? WHERE status = 'claimed' "
                    "AND lease_expires_at IS NOT NULL AND lease_expires_at < ?",
                    (now,),
                )
            else:
                cursor = self._connection.execute(
                    "UPDATE subagent_tasks SET status = 'ready', lease_owner = NULL, "
                    "lease_expires_at = NULL, updated_at = ? WHERE status = 'claimed' "
                    "AND lease_expires_at IS NOT NULL AND lease_expires_at < ? "
                    "AND thread_id = ?",
                    (now, now, thread_id),
                )
        return cursor.rowcount

    def ready_tasks(self, thread_id: str) -> list[dict[str, Any]]:
        with self._lock, self._connection:
            self._refresh_thread(thread_id)
            rows = self._connection.execute(
                "SELECT * FROM subagent_tasks WHERE thread_id = ? AND status = 'ready' "
                "ORDER BY created_at",
                (thread_id,),
            ).fetchall()
        return [self._decode_task(row) for row in rows]

    def get_task(self, task_id: str) -> dict[str, Any]:
        with self._lock:
            row = self._require_task(task_id)
        return self._decode_task(row)

    def get_task_by_logical(
        self,
        thread_id: str,
        logical_task_id: str,
    ) -> dict[str, Any] | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT * FROM subagent_tasks WHERE thread_id = ? AND logical_task_id = ?",
                (thread_id, logical_task_id),
            ).fetchone()
        return self._decode_task(row) if row is not None else None

    def list_tasks(self, thread_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._connection.execute(
                "SELECT * FROM subagent_tasks WHERE thread_id = ? ORDER BY created_at",
                (thread_id,),
            ).fetchall()
        return [self._decode_task(row) for row in rows]

    def dag_view(self, thread_id: str) -> dict[str, Any]:
        """Nodes, edges, statuses, blocked reasons, and host boundary for the UI."""
        tasks = self.list_tasks(thread_id)
        nodes = [
            {
                key: task.get(key)
                for key in (
                    "task_id", "logical_task_id", "agent", "task_type", "request",
                    "depends_on", "status", "blocked_reason", "revision", "origin",
                    "result_preview", "evidence_hash", "created_at", "updated_at",
                )
            }
            for task in tasks
        ]
        edges = [
            {"from": dep, "to": task["logical_task_id"]}
            for task in tasks
            for dep in task["depends_on"]
        ]
        origins = sorted({task["origin"] for task in tasks})
        return {
            "thread_id": thread_id,
            "nodes": nodes,
            "edges": edges,
            "count": len(nodes),
            "host_boundary": {
                "origins": origins,
                "crosses_host_boundary": "handoff" in origins,
            },
        }

    def import_handoff_tasks(
        self,
        *,
        thread_id: str,
        parent_run_id: str,
        nodes: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Import a verified foreign DAG paused; idempotent, never overwrites."""
        imported: list[str] = []
        skipped: list[str] = []
        conflicts: list[str] = []
        now = self._now()
        with self._lock, self._connection:
            for node in nodes:
                logical = str(node["logical_task_id"])
                fingerprint = hashlib.sha256(
                    self._json({key: node[key] for key in sorted(node)}).encode()
                ).hexdigest()
                existing = self._connection.execute(
                    "SELECT content_hash FROM subagent_tasks WHERE thread_id = ? "
                    "AND logical_task_id = ?",
                    (thread_id, logical),
                ).fetchone()
                if existing is not None:
                    if existing["content_hash"] == fingerprint:
                        skipped.append(logical)
                    else:
                        conflicts.append(logical)
                    continue
                complete = node.get("status") == "complete"
                task_id = str(
                    uuid5(NAMESPACE_URL, f"bigbox:{thread_id}:subagent-task:{logical}")
                )
                self._connection.execute(
                    """
                    INSERT INTO subagent_tasks (
                        task_id, logical_task_id, thread_id, parent_run_id, agent,
                        task_type, request, depends_on_json, output_hash,
                        result_preview, status, revision, origin, content_hash,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, '', ?, ?, ?, ?, ?, 'handoff', ?, ?, ?)
                    """,
                    (
                        task_id, logical, thread_id, parent_run_id,
                        str(node["agent"]), str(node["task_type"]),
                        self._json(list(node.get("depends_on") or [])),
                        node.get("evidence_hash") if complete else None,
                        node.get("result_preview") if complete else None,
                        "complete" if complete else "paused",
                        int(node.get("revision") or 1), fingerprint, now, now,
                    ),
                )
                imported.append(logical)
            self._refresh_thread(thread_id)
        return {"imported": imported, "skipped": skipped, "conflicts": conflicts}

    def resume_imported_tasks(self, thread_id: str) -> int:
        """Release handoff-held nodes only after explicit user confirmation."""
        now = self._now()
        with self._lock, self._connection:
            cursor = self._connection.execute(
                "UPDATE subagent_tasks SET status = 'pending', updated_at = ? "
                "WHERE thread_id = ? AND status = 'paused'",
                (now, thread_id),
            )
            self._refresh_thread(thread_id)
        return cursor.rowcount

    def discard_pending_tasks(self, thread_id: str) -> int:
        """Drop nodes that never started; running or finished work is kept."""
        with self._lock, self._connection:
            cursor = self._connection.execute(
                "DELETE FROM subagent_tasks WHERE thread_id = ? AND status IN "
                "('pending', 'ready', 'blocked', 'paused')",
                (thread_id,),
            )
            self._refresh_thread(thread_id)
        return cursor.rowcount

    def timeline(
        self,
        thread_id: str,
        *,
        limit: int = 100,
        preview_chars: int = 200,
    ) -> list[dict[str, Any]]:
        """Aggregate every child message of one thread in durable FIFO order."""
        preview_chars = max(20, min(preview_chars, 1_000))
        rows, identities = self._timeline_rows(thread_id, limit)
        entries = []
        for row in rows:
            payload = json.loads(row["payload_json"])
            text = payload.get("text")
            if not isinstance(text, str):
                text = json.dumps(payload, ensure_ascii=False)
            sender, recipient = self._timeline_endpoints(row, identities)
            entries.append(
                {
                    "message_id": row["message_id"],
                    "subagent_id": row["subagent_id"],
                    "logical_id": row["node_logical_id"],
                    "agent": row["node_agent"],
                    "direction": row["direction"],
                    "kind": row["kind"],
                    "from": sender,
                    "to": recipient,
                    "created_at": row["created_at"],
                    "consumed_at": row["consumed_at"],
                    "preview": text[:preview_chars],
                    "truncated": len(text) > preview_chars,
                }
            )
        return entries

    def timeline_mobile(self, thread_id: str, *, limit: int = 100) -> list[dict[str, Any]]:
        """Safe whitelist for mobile: roles, kind, time, and status only."""
        rows, identities = self._timeline_rows(thread_id, limit)
        entries = []
        for row in rows:
            sender, recipient = self._timeline_endpoints(row, identities)
            entries.append(
                {
                    "message_id": row["message_id"],
                    "kind": row["kind"],
                    "from": sender,
                    "to": recipient,
                    "created_at": row["created_at"],
                    "status": "consumed" if row["consumed_at"] else "pending",
                }
            )
        return entries

    def _timeline_rows(
        self,
        thread_id: str,
        limit: int,
    ) -> tuple[list[sqlite3.Row], dict[str, str]]:
        with self._lock:
            rows = self._connection.execute(
                "SELECT m.*, s.logical_id AS node_logical_id, s.agent AS node_agent "
                "FROM subagent_messages m JOIN subagents s "
                "ON s.subagent_id = m.subagent_id WHERE s.thread_id = ? "
                "ORDER BY m.message_id LIMIT ?",
                (thread_id, max(1, min(limit, 200))),
            ).fetchall()
            identities = {
                row["subagent_id"]: row["logical_id"]
                for row in self._connection.execute(
                    "SELECT subagent_id, logical_id FROM subagents WHERE thread_id = ?",
                    (thread_id,),
                ).fetchall()
            }
        return rows, identities

    @staticmethod
    def _timeline_endpoints(
        row: sqlite3.Row,
        identities: dict[str, str],
    ) -> tuple[str, str]:
        node = identities.get(row["subagent_id"], "subagent")
        if row["direction"] == "parent_to_child":
            return "parent", node
        if row["direction"] == "peer_to_peer":
            sender = identities.get(row["sender_subagent_id"]) or "subagent"
            recipient = identities.get(row["recipient_subagent_id"]) or node
            return sender, recipient
        return node, "parent"

    def _validate_depends_on(
        self,
        thread_id: str,
        logical_task_id: str,
        depends_on: list[str] | None,
    ) -> list[str]:
        """Validate dependencies; callers must already hold the store lock."""
        deps = [str(item) for item in (depends_on or [])][:20]
        if len(set(deps)) != len(deps):
            raise ValueError("Duplicate task dependencies are not allowed")
        if logical_task_id in deps:
            raise ValueError("A task cannot depend on itself")
        rows: dict[str, sqlite3.Row] = {}
        for row in self._connection.execute(
            "SELECT * FROM subagent_tasks WHERE thread_id = ?", (thread_id,)
        ).fetchall():
            rows[row["logical_task_id"]] = row
        for dep in deps:
            if dep in rows:
                continue
            owner = self._connection.execute(
                "SELECT thread_id FROM subagent_tasks WHERE logical_task_id = ? LIMIT 1",
                (dep,),
            ).fetchone()
            if owner is not None:
                raise PermissionError(
                    "depends_on references a different parent context"
                )
            raise ValueError(f"Unknown task dependency: {dep}")
        graph = {
            logical: json.loads(row["depends_on_json"]) for logical, row in rows.items()
        }
        graph[logical_task_id] = deps
        stack, seen = [logical_task_id], set()
        while stack:
            current = stack.pop()
            for dep in graph.get(current, []):
                if dep == logical_task_id:
                    raise ValueError("Subagent task dependency cycle detected")
                if dep not in seen:
                    seen.add(dep)
                    stack.append(dep)
        return deps

    def _refresh_thread(self, thread_id: str) -> None:
        """Recompute pending/ready/blocked from durable dependency outcomes."""
        rows = self._connection.execute(
            "SELECT * FROM subagent_tasks WHERE thread_id = ?", (thread_id,)
        ).fetchall()
        statuses = {row["logical_task_id"]: row["status"] for row in rows}
        now = self._now()
        for row in rows:
            if row["status"] not in TASK_ACTIVE_STATUSES:
                continue
            deps = json.loads(row["depends_on_json"])
            failed = [
                {"logical_task_id": dep, "status": statuses[dep]}
                for dep in deps
                if statuses.get(dep) in TASK_FAILED_STATUSES
            ]
            if failed:
                status, reason = "blocked", self._json({"blocked_by": failed})
            elif all(statuses.get(dep) == "complete" for dep in deps):
                status, reason = "ready", None
            else:
                status, reason = "pending", None
            if status != row["status"] or reason != row["blocked_reason_json"]:
                self._connection.execute(
                    "UPDATE subagent_tasks SET status = ?, blocked_reason_json = ?, "
                    "updated_at = ? WHERE task_id = ?",
                    (status, reason, now, row["task_id"]),
                )

    @staticmethod
    def _transitive_dependents(
        known: dict[str, sqlite3.Row],
        logical_task_id: str,
    ) -> set[str]:
        dependents: dict[str, list[str]] = {}
        for logical, row in known.items():
            for dep in json.loads(row["depends_on_json"]):
                dependents.setdefault(dep, []).append(logical)
        result: set[str] = set()
        stack = [logical_task_id]
        while stack:
            for child in dependents.get(stack.pop(), []):
                if child not in result:
                    result.add(child)
                    stack.append(child)
        return result

    def _archive_task_evidence(self, row: sqlite3.Row, now: str) -> None:
        log = json.loads(row["evidence_log_json"])
        log.append(
            {
                "revision": int(row["revision"]),
                "status": row["status"],
                "request": row["request"][:2_000],
                "output_hash": row["output_hash"],
                "result_preview": row["result_preview"],
                "archived_at": now,
            }
        )
        self._connection.execute(
            "UPDATE subagent_tasks SET evidence_log_json = ? WHERE task_id = ?",
            (self._json(log[-20:]), row["task_id"]),
        )

    @staticmethod
    def _task_content_hash(
        agent: str,
        task_type: str,
        request: str,
        depends_on: list[str],
        revision: int,
    ) -> str:
        canonical = json.dumps(
            {
                "agent": agent,
                "task_type": task_type,
                "request": request,
                "depends_on": depends_on,
                "revision": revision,
            },
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(canonical.encode()).hexdigest()

    def _require_task(self, task_id: str) -> sqlite3.Row:
        row = self._connection.execute(
            "SELECT * FROM subagent_tasks WHERE task_id = ?", (task_id,)
        ).fetchone()
        if row is None:
            raise KeyError(task_id)
        return row

    @staticmethod
    def _decode_task(row: sqlite3.Row) -> dict[str, Any]:
        value = dict(row)
        value["depends_on"] = json.loads(value.pop("depends_on_json"))
        value["evidence_log"] = json.loads(value.pop("evidence_log_json"))
        reason = value.pop("blocked_reason_json")
        value["blocked_reason"] = json.loads(reason) if reason else None
        value["evidence_hash"] = value.get("output_hash")
        return value

    def erase_thread(self, thread_id: str) -> int:
        """Erase child content while retaining content-free lifecycle identities."""
        now = self._now()
        with self._lock, self._connection:
            rows = self._connection.execute(
                "SELECT subagent_id FROM subagents WHERE thread_id = ?",
                (thread_id,),
            ).fetchall()
            self._connection.execute(
                "UPDATE subagent_tasks SET request = '[deleted]', result_preview = NULL, "
                "evidence_log_json = '[]', updated_at = ? WHERE thread_id = ?",
                (now, thread_id),
            )
            if not rows:
                return 0
            self._connection.execute(
                "UPDATE subagents SET request = '[deleted]', authority_json = '{}', "
                "result_json = '{}', verification_json = '{}', checkpoint_json = '{}', "
                "updated_at = ? "
                "WHERE thread_id = ?",
                (now, thread_id),
            )
            self._connection.execute(
                "UPDATE subagent_messages SET payload_json = '{}' WHERE subagent_id IN "
                "(SELECT subagent_id FROM subagents WHERE thread_id = ?)",
                (thread_id,),
            )
            return len(rows)

    def _require(self, subagent_id: str) -> sqlite3.Row:
        row = self._connection.execute(
            "SELECT * FROM subagents WHERE subagent_id = ?", (subagent_id,)
        ).fetchone()
        if row is None:
            raise KeyError(subagent_id)
        return row

    def close(self) -> None:
        with self._lock:
            self._connection.close()

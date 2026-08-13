"""Cross-device organization audit outbox: value-free, bounded, idempotent.

Collects the already value-free local audit facts (plugin events and Hook
events) into a persistent outbox and delivers them through a transport that
follows the task-04 ``LocalFileTransport`` convention; encrypted remote
connectors plug into the same ``OrgAuditTransport`` protocol later.

Hard privacy rules — an uploaded event carries only:
- host id and portable project key (never a filesystem path),
- organization policy revisions in effect,
- plugin/Hook stable ids and definition hashes,
- event type, result code, duration bucket, and timestamp.

Hook input/output, command arguments, paths, prompts, and secrets are never
read here, let alone uploaded. Delivery failures never block approved local
low-risk flows: ``sync()`` captures transport errors into the outbox row and
returns normally.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from capabilities.org_plugin_policy import resolve_org_plugin_policy

OUTBOX_SCHEMA_VERSION = 1
MAX_OUTBOX_EVENTS = 5_000
MAX_OUTBOX_BYTES = 4 * 1024 * 1024
MAX_DELIVERY_BATCH = 500
MAX_DELIVERY_ATTEMPTS = 5
_DURATION_BUCKETS = ((100, "lt_100ms"), (1_000, "lt_1s"), (10_000, "lt_10s"))

# Exact whitelist of fields an uploaded audit event may contain.
EVENT_FIELD_WHITELIST = frozenset(
    {
        "schema",
        "kind",
        "stable_id",
        "plugin_id",
        "definition_hash",
        "event_type",
        "result_code",
        "duration_bucket",
        "occurred_at",
        "host_id",
        "project_key",
        "policy_revisions",
        "idempotency_key",
    }
)


class OrgAuditTransport(Protocol):
    """Delivery connector; returns the idempotency keys it durably accepted."""

    def deliver(self, events: list[dict[str, Any]]) -> list[str]: ...


class LocalFileAuditTransport:
    """Append delivered events as JSONL inside an authorized root."""

    def __init__(self, path: str | Path, *, allowed_root: str | Path) -> None:
        self.path = Path(path).expanduser().resolve()
        self.allowed_root = Path(allowed_root).expanduser().resolve()

    def deliver(self, events: list[dict[str, Any]]) -> list[str]:
        root = self.allowed_root
        if self.path != root and root not in self.path.parents:
            raise PermissionError("Audit delivery file is outside authorized roots")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as handle:
            for event in events:
                handle.write(
                    json.dumps(event, ensure_ascii=False, sort_keys=True) + "\n"
                )
        return [event["idempotency_key"] for event in events]


def duration_bucket(duration_ms: int | None) -> str | None:
    if duration_ms is None:
        return None
    for ceiling, label in _DURATION_BUCKETS:
        if duration_ms < ceiling:
            return label
    return "gte_10s"


class OrgAuditService:
    """Bounded, idempotent, crash-safe outbox over the local audit tables."""

    def __init__(
        self,
        database: str | Path,
        *,
        plugin_database: str | Path,
        hook_database: str | Path,
        policy_store: Any,
        host_id: str | None = None,
        project_key_resolver: Any = None,
        transport: OrgAuditTransport | None = None,
        max_events: int = MAX_OUTBOX_EVENTS,
        max_bytes: int = MAX_OUTBOX_BYTES,
        now_provider: Any = None,
    ) -> None:
        self.database = Path(database)
        self.database.parent.mkdir(parents=True, exist_ok=True)
        self.plugin_database = Path(plugin_database)
        self.hook_database = Path(hook_database)
        self.policy_store = policy_store
        self.host_id = host_id
        self.project_key_resolver = project_key_resolver
        self.transport = transport
        self.max_events = max(10, int(max_events))
        self.max_bytes = max(10_000, int(max_bytes))
        self._now_provider = now_provider
        with self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS org_audit_outbox (
                    idempotency_key TEXT PRIMARY KEY,
                    event_json TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    attempts INTEGER NOT NULL DEFAULT 0,
                    last_error TEXT,
                    created_at TEXT NOT NULL,
                    synced_at TEXT
                );
                CREATE TABLE IF NOT EXISTS org_audit_watermarks (
                    source TEXT PRIMARY KEY,
                    last_created_at TEXT NOT NULL,
                    last_event_id TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS org_audit_counters (
                    name TEXT PRIMARY KEY,
                    value INTEGER NOT NULL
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
    def _read_events(
        database: Path, query: str, watermark: tuple[str, str] | None
    ) -> list[dict[str, Any]]:
        if not database.is_file():
            return []
        connection = sqlite3.connect(database, timeout=30)
        connection.row_factory = sqlite3.Row
        try:
            if watermark is None:
                rows = connection.execute(query + " LIMIT 5000").fetchall()
            else:
                rows = connection.execute(
                    query.replace(
                        "ORDER BY",
                        "WHERE (created_at > ? OR (created_at = ? AND event_id > ?)) "
                        "ORDER BY",
                    )
                    + " LIMIT 5000",
                    (watermark[0], watermark[0], watermark[1]),
                ).fetchall()
            return [dict(row) for row in rows]
        except sqlite3.Error:
            return []
        finally:
            connection.close()

    # ---- collection -------------------------------------------------------

    def _now_moment(self) -> datetime | None:
        if self._now_provider is None:
            return None
        return self._now_provider()

    def _policy_context(self) -> dict[str, Any]:
        policy = resolve_org_plugin_policy(
            self.policy_store,
            host_id=self.host_id,
            project_key=self._safe_project_key(),
            now=self._now_moment(),
        )
        return {"project_key": self._safe_project_key(), "policy": policy}

    def _base_event(self, kind: str, context: dict[str, Any]) -> dict[str, Any]:
        policy = context["policy"]
        return {
            "schema": OUTBOX_SCHEMA_VERSION,
            "kind": kind,
            "host_id": self.host_id,
            "project_key": context["project_key"],
            "policy_revisions": {
                summary["org_id"]: summary["revision"]
                for summary in policy["orgs"]
                if summary.get("has_plugin_policy")
            },
        }

    def _collect_source(
        self,
        connection: sqlite3.Connection,
        *,
        source: str,
        rows: list[dict[str, Any]],
        build: Any,
        context: dict[str, Any],
    ) -> int:
        enqueued = 0
        last_created = last_id = None
        for row in rows:
            event = build(row, context)
            key = hashlib.sha256(f"{source}:{row['event_id']}".encode()).hexdigest()
            event["idempotency_key"] = key
            unknown = set(event) - EVENT_FIELD_WHITELIST
            if unknown:
                raise RuntimeError(f"Audit event escapes field whitelist: {unknown}")
            cursor = connection.execute(
                "INSERT OR IGNORE INTO org_audit_outbox "
                "(idempotency_key, event_json, status, attempts, created_at) "
                "VALUES (?, ?, 'pending', 0, ?)",
                (key, json.dumps(event, ensure_ascii=False, sort_keys=True), self._now()),
            )
            enqueued += cursor.rowcount
            last_created, last_id = row["created_at"], row["event_id"]
        if last_created is not None:
            connection.execute(
                "INSERT INTO org_audit_watermarks VALUES (?, ?, ?) "
                "ON CONFLICT(source) DO UPDATE SET last_created_at=excluded.last_created_at, "
                "last_event_id=excluded.last_event_id",
                (source, last_created, last_id),
            )
        return enqueued

    def collect(self, *, context: dict[str, Any] | None = None) -> int:
        """Incrementally enqueue new local audit facts; idempotent by event id."""
        context = context or self._policy_context()
        policy = context["policy"]
        if policy["enforced"] and policy["expired_only"] and (
            policy["audit_expired"] == "block_new"
        ):
            # Organization chose to stop new org-audit collection once its
            # policy can no longer be refreshed; local audit tables still fill.
            with self._connect() as connection:
                connection.execute(
                    "INSERT INTO org_audit_counters VALUES ('skipped_expired', 1) "
                    "ON CONFLICT(name) DO UPDATE SET value=value+1"
                )
            return 0
        enqueued = 0
        with self._connect() as connection:
            for source, database, query, build in self._sources():
                row = connection.execute(
                    "SELECT last_created_at, last_event_id FROM org_audit_watermarks "
                    "WHERE source=?",
                    (source,),
                ).fetchone()
                watermark = (
                    (row["last_created_at"], row["last_event_id"])
                    if row is not None
                    else None
                )
                rows = self._read_events(database, query, watermark)
                enqueued += self._collect_source(
                    connection, source=source, rows=rows, build=build, context=context
                )
        return enqueued

    def _sources(self) -> list[tuple[str, Path, str, Any]]:
        plugin_query = (
            "SELECT event_id, plugin_id, action, fingerprint, created_at "
            "FROM plugin_events ORDER BY created_at, event_id"
        )
        hook_query = (
            "SELECT event_id, hook_id, plugin_id, definition_hash, hook_event, "
            "outcome, duration_ms, execution_kind, created_at "
            "FROM hook_events ORDER BY created_at, event_id"
        )

        def build_plugin(row: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
            return {
                **self._base_event("plugin", context),
                "stable_id": row["plugin_id"],
                "plugin_id": row["plugin_id"],
                "definition_hash": row.get("fingerprint"),
                "event_type": row["action"],
                "result_code": "recorded",
                "duration_bucket": None,
                "occurred_at": row["created_at"],
            }

        def build_hook(row: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
            return {
                **self._base_event("hook", context),
                "stable_id": row["hook_id"],
                "plugin_id": row["plugin_id"],
                "definition_hash": row["definition_hash"],
                "event_type": f"{row['hook_event']}:{row.get('execution_kind') or 'lifecycle'}",
                "result_code": row["outcome"],
                "duration_bucket": duration_bucket(row.get("duration_ms")),
                "occurred_at": row["created_at"],
            }

        return [
            ("plugin_events", self.plugin_database, plugin_query, build_plugin),
            ("hook_events", self.hook_database, hook_query, build_hook),
        ]

    # ---- bounds -------------------------------------------------------------

    def enforce_bounds(self) -> dict[str, int]:
        """Drop oldest rows past the caps: synced first, then oldest pending."""
        dropped_synced = dropped_pending = 0
        with self._connect() as connection:

            def over_limits() -> bool:
                row = connection.execute(
                    "SELECT COUNT(*) AS count, COALESCE(SUM(LENGTH(event_json)), 0) "
                    "AS bytes FROM org_audit_outbox"
                ).fetchone()
                return row["count"] > self.max_events or row["bytes"] > self.max_bytes

            while over_limits():
                row = connection.execute(
                    "SELECT idempotency_key, status FROM org_audit_outbox "
                    "ORDER BY CASE status WHEN 'synced' THEN 0 ELSE 1 END, "
                    "created_at ASC LIMIT 1"
                ).fetchone()
                if row is None:
                    break
                connection.execute(
                    "DELETE FROM org_audit_outbox WHERE idempotency_key=?",
                    (row["idempotency_key"],),
                )
                if row["status"] == "synced":
                    dropped_synced += 1
                else:
                    dropped_pending += 1
            if dropped_synced:
                connection.execute(
                    "INSERT INTO org_audit_counters VALUES ('dropped_synced', ?) "
                    "ON CONFLICT(name) DO UPDATE SET value=value+excluded.value",
                    (dropped_synced,),
                )
            if dropped_pending:
                connection.execute(
                    "INSERT INTO org_audit_counters VALUES ('dropped_pending', ?) "
                    "ON CONFLICT(name) DO UPDATE SET value=value+excluded.value",
                    (dropped_pending,),
                )
        return {"dropped_synced": dropped_synced, "dropped_pending": dropped_pending}

    # ---- delivery -----------------------------------------------------------

    def sync(self) -> dict[str, Any]:
        """Collect, bound, and attempt delivery; transport outages never raise."""
        enqueued = self.collect()
        bounds = self.enforce_bounds()
        delivered = 0
        delivery_error = None
        policy = resolve_org_plugin_policy(
            self.policy_store,
            host_id=self.host_id,
            project_key=self._safe_project_key(),
            now=self._now_moment(),
        )
        delivery_held = bool(
            policy["enforced"]
            and policy["expired_only"]
            and policy["audit_expired"] == "continue_local"
        )
        if self.transport is not None and not delivery_held:
            with self._connect() as connection:
                rows = connection.execute(
                    "SELECT idempotency_key, event_json FROM org_audit_outbox "
                    "WHERE status IN ('pending', 'failed') AND attempts < ? "
                    "ORDER BY created_at ASC LIMIT ?",
                    (MAX_DELIVERY_ATTEMPTS, MAX_DELIVERY_BATCH),
                ).fetchall()
            events = [json.loads(row["event_json"]) for row in rows]
            if events:
                try:
                    acked = set(self.transport.deliver(events))
                except Exception as exc:  # noqa: BLE001 - outages stay local
                    delivery_error = f"{type(exc).__name__}"[:80]
                    acked = set()
                with self._connect() as connection:
                    now = self._now()
                    for row, event in zip(rows, events):
                        key = row["idempotency_key"]
                        if key in acked:
                            connection.execute(
                                "UPDATE org_audit_outbox SET status='synced', "
                                "synced_at=?, last_error=NULL WHERE idempotency_key=?",
                                (now, key),
                            )
                            delivered += 1
                        else:
                            connection.execute(
                                "UPDATE org_audit_outbox SET attempts=attempts+1, "
                                "last_error=?, status=CASE WHEN attempts+1 >= ? "
                                "THEN 'failed' ELSE 'pending' END "
                                "WHERE idempotency_key=?",
                                (
                                    delivery_error or "not_acknowledged",
                                    MAX_DELIVERY_ATTEMPTS,
                                    key,
                                ),
                            )
        status = self.status()
        status.update(
            {
                "enqueued": enqueued,
                "delivered": delivered,
                "delivery_error": delivery_error,
                "delivery_held": delivery_held,
                **bounds,
            }
        )
        return status

    def _safe_project_key(self) -> str | None:
        if self.project_key_resolver is None:
            return None
        try:
            return self.project_key_resolver()
        except Exception:  # noqa: BLE001 - identity must never break audit
            return None

    # ---- status ---------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        with self._connect() as connection:
            counts = {
                row["status"]: row["count"]
                for row in connection.execute(
                    "SELECT status, COUNT(*) AS count FROM org_audit_outbox "
                    "GROUP BY status"
                ).fetchall()
            }
            last_sync = connection.execute(
                "SELECT MAX(synced_at) AS value FROM org_audit_outbox "
                "WHERE status='synced'"
            ).fetchone()["value"]
            counters = {
                row["name"]: row["value"]
                for row in connection.execute(
                    "SELECT name, value FROM org_audit_counters"
                ).fetchall()
            }
            last_error_row = connection.execute(
                "SELECT last_error FROM org_audit_outbox "
                "WHERE last_error IS NOT NULL "
                "ORDER BY created_at DESC LIMIT 1"
            ).fetchone()
        return {
            "pending": counts.get("pending", 0),
            "synced": counts.get("synced", 0),
            "failed": counts.get("failed", 0),
            "dropped_synced": counters.get("dropped_synced", 0),
            "dropped_pending": counters.get("dropped_pending", 0),
            "skipped_expired": counters.get("skipped_expired", 0),
            "last_sync_at": last_sync,
            "last_error": last_error_row["last_error"] if last_error_row else None,
            "transport_configured": self.transport is not None,
            "max_events": self.max_events,
            "max_bytes": self.max_bytes,
        }

    def pending_events(self, *, limit: int = 100) -> list[dict[str, Any]]:
        """Inspect queued events (already whitelisted and value-free)."""
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT event_json FROM org_audit_outbox WHERE status='pending' "
                "ORDER BY created_at ASC LIMIT ?",
                (max(1, min(int(limit), 500)),),
            ).fetchall()
        return [json.loads(row["event_json"]) for row in rows]

    @staticmethod
    def mobile_projection(status: dict[str, Any]) -> dict[str, Any]:
        """Cross-host projection whitelist: counters and timestamps only."""
        return {
            "pending": status["pending"],
            "synced": status["synced"],
            "failed": status["failed"],
            "dropped_pending": status["dropped_pending"],
            "last_sync_at": status["last_sync_at"],
            "transport_configured": status["transport_configured"],
        }

"""Thread-safe in-process relay store.

The interface intentionally stays small so production Redis storage can replace
this implementation without changing the HTTP protocol.
"""

from __future__ import annotations

import sqlite3
from collections import deque
from datetime import datetime, timedelta
from pathlib import Path
from threading import RLock

from .models import Party, QueuedEnvelope, RelayEnvelope, utc_now


class DuplicateMessageError(ValueError):
    pass


class RelayStore:
    def __init__(self, *, retention_seconds: int = 86_400) -> None:
        self.retention = timedelta(seconds=retention_seconds)
        self._queues: dict[Party, deque[QueuedEnvelope]] = {
            "phone": deque(),
            "computer": deque(),
        }
        self._known_ids: set[str] = set()
        self._last_seen: dict[Party, datetime | None] = {
            "phone": None,
            "computer": None,
        }
        self._lock = RLock()

    def enqueue(self, envelope: RelayEnvelope) -> QueuedEnvelope:
        now = utc_now()
        with self._lock:
            self._purge(now)
            if envelope.message_id in self._known_ids:
                raise DuplicateMessageError(envelope.message_id)
            queued = QueuedEnvelope(
                envelope=envelope,
                queued_at=now,
                expires_at=now + self.retention,
            )
            self._queues[envelope.recipient].append(queued)
            self._known_ids.add(envelope.message_id)
            self._last_seen[envelope.sender] = now
            return queued

    def next_for(self, recipient: Party) -> QueuedEnvelope | None:
        now = utc_now()
        with self._lock:
            self._purge(now)
            self._last_seen[recipient] = now
            queue = self._queues[recipient]
            return queue[0] if queue else None

    def acknowledge(self, recipient: Party, message_id: str) -> bool:
        with self._lock:
            queue = self._queues[recipient]
            for index, queued in enumerate(queue):
                if queued.envelope.message_id == message_id:
                    del queue[index]
                    self._known_ids.discard(message_id)
                    return True
            return False

    def touch(self, party: Party) -> datetime:
        now = utc_now()
        with self._lock:
            self._last_seen[party] = now
        return now

    def presence(self, party: Party, *, max_age_seconds: int = 45) -> tuple[bool, datetime | None]:
        with self._lock:
            last_seen = self._last_seen[party]
        online = bool(last_seen and utc_now() - last_seen <= timedelta(seconds=max_age_seconds))
        return online, last_seen

    def _purge(self, now: datetime) -> None:
        for queue in self._queues.values():
            while queue and queue[0].expires_at <= now:
                expired = queue.popleft()
                self._known_ids.discard(expired.envelope.message_id)


class SqliteRelayStore:
    """Durable single-instance queue for the personal relay deployment."""

    def __init__(self, path: str | Path, *, retention_seconds: int = 86_400) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.retention = timedelta(seconds=retention_seconds)
        self._lock = RLock()
        with self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS messages (
                    message_id TEXT PRIMARY KEY,
                    recipient TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    queued_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_messages_recipient_queue
                    ON messages(recipient, queued_at);
                CREATE TABLE IF NOT EXISTS presence (
                    party TEXT PRIMARY KEY,
                    last_seen TEXT NOT NULL
                );
                """
            )

    def enqueue(self, envelope: RelayEnvelope) -> QueuedEnvelope:
        now = utc_now()
        queued = QueuedEnvelope(
            envelope=envelope,
            queued_at=now,
            expires_at=now + self.retention,
        )
        with self._lock, self._connect() as connection:
            self._purge(connection, now)
            try:
                connection.execute(
                    """
                    INSERT INTO messages(
                        message_id, recipient, payload, queued_at, expires_at
                    ) VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        envelope.message_id,
                        envelope.recipient,
                        queued.model_dump_json(),
                        queued.queued_at.isoformat(),
                        queued.expires_at.isoformat(),
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise DuplicateMessageError(envelope.message_id) from exc
            self._touch(connection, envelope.sender, now)
        return queued

    def next_for(self, recipient: Party) -> QueuedEnvelope | None:
        now = utc_now()
        with self._lock, self._connect() as connection:
            self._purge(connection, now)
            self._touch(connection, recipient, now)
            row = connection.execute(
                """
                SELECT payload FROM messages
                WHERE recipient = ?
                ORDER BY queued_at, rowid
                LIMIT 1
                """,
                (recipient,),
            ).fetchone()
        return QueuedEnvelope.model_validate_json(row[0]) if row else None

    def acknowledge(self, recipient: Party, message_id: str) -> bool:
        with self._lock, self._connect() as connection:
            cursor = connection.execute(
                "DELETE FROM messages WHERE recipient = ? AND message_id = ?",
                (recipient, message_id),
            )
            return cursor.rowcount > 0

    def touch(self, party: Party) -> datetime:
        now = utc_now()
        with self._lock, self._connect() as connection:
            self._touch(connection, party, now)
        return now

    def presence(self, party: Party, *, max_age_seconds: int = 45) -> tuple[bool, datetime | None]:
        with self._lock, self._connect() as connection:
            row = connection.execute(
                "SELECT last_seen FROM presence WHERE party = ?",
                (party,),
            ).fetchone()
        last_seen = datetime.fromisoformat(row[0]) if row else None
        online = bool(last_seen and utc_now() - last_seen <= timedelta(seconds=max_age_seconds))
        return online, last_seen

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path, timeout=10)

    @staticmethod
    def _touch(connection: sqlite3.Connection, party: Party, now: datetime) -> None:
        connection.execute(
            """
            INSERT INTO presence(party, last_seen) VALUES (?, ?)
            ON CONFLICT(party) DO UPDATE SET last_seen = excluded.last_seen
            """,
            (party, now.isoformat()),
        )

    @staticmethod
    def _purge(connection: sqlite3.Connection, now: datetime) -> None:
        connection.execute(
            "DELETE FROM messages WHERE expires_at <= ?",
            (now.isoformat(),),
        )

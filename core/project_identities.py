"""Persistent checkout identities for path-independent project references."""

from __future__ import annotations

import hashlib
import re
import sqlite3
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4


class ProjectIdentityStore:
    """Map opaque local IDs to checkouts without modifying repositories."""

    def __init__(self, database: str | Path) -> None:
        self.database = Path(database)
        self.database.parent.mkdir(parents=True, exist_ok=True)
        self._lock = Lock()
        self._portable_cache: dict[Path, str | None] = {}
        with self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS project_identities (
                    project_id TEXT PRIMARY KEY,
                    project_path TEXT NOT NULL UNIQUE,
                    portable_key TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_project_identities_portable
                ON project_identities(portable_key);
                CREATE TABLE IF NOT EXISTS project_host_identity (
                    singleton INTEGER PRIMARY KEY CHECK(singleton = 1),
                    host_id TEXT NOT NULL UNIQUE,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS project_identity_bindings (
                    source_host_id TEXT NOT NULL,
                    source_project_id TEXT NOT NULL,
                    portable_key TEXT NOT NULL,
                    local_project_id TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY(source_host_id, source_project_id),
                    FOREIGN KEY(local_project_id) REFERENCES project_identities(project_id)
                );
                CREATE TABLE IF NOT EXISTS project_identity_binding_events (
                    event_id TEXT PRIMARY KEY,
                    source_host_id TEXT NOT NULL,
                    source_project_id TEXT NOT NULL,
                    portable_key TEXT NOT NULL,
                    local_project_id TEXT NOT NULL,
                    action TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                """
            )
            row = connection.execute(
                "SELECT host_id FROM project_host_identity WHERE singleton = 1"
            ).fetchone()
            if row is None:
                connection.execute(
                    "INSERT INTO project_host_identity VALUES (1, ?, ?)",
                    (f"host_{uuid4().hex}", self._now()),
                )

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database, timeout=30)
        connection.row_factory = sqlite3.Row
        return connection

    @staticmethod
    def _now() -> str:
        return datetime.now(UTC).isoformat()

    @classmethod
    def portable_key(cls, project_path: str | Path) -> str | None:
        """Hash a credential-free normalized Git origin; never persist the URL."""
        path = Path(project_path).resolve()
        if cls._git_marker(path) is None:
            return None
        try:
            result = subprocess.run(
                ["git", "-C", str(path), "config", "--get", "remote.origin.url"],
                check=False,
                capture_output=True,
                text=True,
                timeout=2,
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        raw = result.stdout.strip()
        if result.returncode != 0 or not raw or len(raw) > 4_000:
            return None
        normalized = cls._normalize_remote(raw)
        if normalized is None:
            return None
        return f"git_{hashlib.sha256(normalized.encode()).hexdigest()}"

    @staticmethod
    def _git_marker(path: Path) -> Path | None:
        for directory in (path, *path.parents):
            marker = directory / ".git"
            if marker.exists():
                return marker.resolve()
        return None

    def _portable_key_for(self, path: str) -> str | None:
        marker = self._git_marker(Path(path))
        if marker is None:
            return None
        if marker not in self._portable_cache:
            self._portable_cache[marker] = self.portable_key(path)
        return self._portable_cache[marker]

    def portable_key_for(self, project_path: str | Path) -> str | None:
        """Cached credential-free portable key for one local checkout."""
        return self._portable_key_for(str(Path(project_path).resolve()))

    def list_identities(self) -> list[dict[str, Any]]:
        """List registered checkouts with their portable keys, if any."""
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT project_path, portable_key FROM project_identities"
            ).fetchall()
        return [dict(row) for row in rows]

    @staticmethod
    def _normalize_remote(value: str) -> str | None:
        scp = re.fullmatch(r"(?:[^@/]+@)?([^:/]+):(.+)", value)
        if scp and "://" not in value:
            host, path = scp.groups()
            if len(host) == 1 and host.isalpha():
                return None
        else:
            parsed = urlsplit(value)
            if parsed.scheme not in {"http", "https", "ssh", "git"} or not parsed.hostname:
                return None
            host, path = parsed.hostname, parsed.path
        clean_path = path.strip("/").removesuffix(".git")
        if not clean_path:
            return None
        return f"{host.casefold()}/{clean_path}"

    def get_or_create(self, project_path: str | Path) -> dict[str, Any]:
        path = str(Path(project_path).resolve())
        with self._lock, self._connect() as connection:
            return self._get_or_create(connection, path)

    def get_or_create_many(
        self, project_paths: list[str | Path]
    ) -> dict[str, dict[str, Any]]:
        """Resolve a catalog through one lock, connection, and transaction."""
        normalized = [str(Path(path).resolve()) for path in project_paths]
        with self._lock, self._connect() as connection:
            return {
                path: self._get_or_create(connection, path)
                for path in normalized
            }

    def host_id(self) -> str:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT host_id FROM project_host_identity WHERE singleton = 1"
            ).fetchone()
        assert row is not None
        return str(row["host_id"])

    def bind_external(
        self,
        *,
        source_host_id: str,
        source_project_id: str,
        portable_key: str,
        local_project_id: str,
    ) -> dict[str, Any]:
        """Explicitly map one foreign checkout reference to one local checkout."""
        if source_host_id == self.host_id():
            raise ValueError("Local project identities do not require external binding")
        local_path = self.resolve(local_project_id)
        if local_path is None or not local_path.is_dir():
            raise ValueError("Binding target project does not exist")
        local = self.get_or_create(local_path)
        if local.get("portable_key") != portable_key:
            raise ValueError("Binding target does not match the portable project identity")
        now = self._now()
        with self._lock, self._connect() as connection:
            connection.execute(
                "INSERT INTO project_identity_bindings VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(source_host_id, source_project_id) DO UPDATE SET "
                "portable_key = excluded.portable_key, "
                "local_project_id = excluded.local_project_id, updated_at = excluded.updated_at",
                (
                    source_host_id,
                    source_project_id,
                    portable_key,
                    local_project_id,
                    now,
                    now,
                ),
            )
            connection.execute(
                "INSERT INTO project_identity_binding_events VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    f"project_binding_event_{uuid4().hex}",
                    source_host_id,
                    source_project_id,
                    portable_key,
                    local_project_id,
                    "set_project_binding",
                    now,
                ),
            )
        return {
            "source_host_id": source_host_id,
            "source_project_id": source_project_id,
            "portable_key": portable_key,
            "local_project_id": local_project_id,
            "updated_at": now,
        }

    def resolve_external(
        self, source_host_id: str, source_project_id: str, portable_key: str | None
    ) -> Path | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT portable_key, local_project_id FROM project_identity_bindings "
                "WHERE source_host_id = ? AND source_project_id = ?",
                (str(source_host_id), str(source_project_id)),
            ).fetchone()
        if row is None:
            return None
        if portable_key and str(row["portable_key"]) != portable_key:
            raise ValueError("External project binding portable key changed")
        return self.resolve(str(row["local_project_id"]))

    def bindings(self) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT source_host_id, source_project_id, portable_key, "
                "local_project_id, created_at, updated_at FROM project_identity_bindings "
                "ORDER BY updated_at DESC, source_host_id, source_project_id"
            ).fetchall()
        return [dict(row) for row in rows]

    def binding_events(self, *, limit: int = 50) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM project_identity_binding_events "
                "ORDER BY created_at DESC, event_id DESC LIMIT ?",
                (max(1, min(int(limit), 100)),),
            ).fetchall()
        return [dict(row) for row in rows]

    def delete_binding(
        self, source_host_id: str, source_project_id: str
    ) -> dict[str, Any] | None:
        """Remove one exact mapping and append its value-free receipt atomically."""
        now = self._now()
        with self._lock, self._connect() as connection:
            row = connection.execute(
                "SELECT portable_key, local_project_id FROM project_identity_bindings "
                "WHERE source_host_id = ? AND source_project_id = ?",
                (source_host_id, source_project_id),
            ).fetchone()
            if row is None:
                return None
            connection.execute(
                "DELETE FROM project_identity_bindings WHERE source_host_id = ? "
                "AND source_project_id = ?",
                (source_host_id, source_project_id),
            )
            event = {
                "event_id": f"project_binding_event_{uuid4().hex}",
                "source_host_id": source_host_id,
                "source_project_id": source_project_id,
                "portable_key": str(row["portable_key"]),
                "local_project_id": str(row["local_project_id"]),
                "action": "delete_project_binding",
                "created_at": now,
            }
            connection.execute(
                "INSERT INTO project_identity_binding_events VALUES (?, ?, ?, ?, ?, ?, ?)",
                tuple(event.values()),
            )
        return event

    def _get_or_create(
        self, connection: sqlite3.Connection, path: str
    ) -> dict[str, Any]:
        row = connection.execute(
            "SELECT * FROM project_identities WHERE project_path = ?", (path,)
        ).fetchone()
        if row is not None:
            return self._public(dict(row))
        portable = self._portable_key_for(path)
        moved = None
        if portable:
            candidates = connection.execute(
                "SELECT * FROM project_identities WHERE portable_key = ?",
                (portable,),
            ).fetchall()
            missing = [
                item for item in candidates if not Path(item["project_path"]).is_dir()
            ]
            if len(candidates) == 1 and len(missing) == 1:
                moved = missing[0]
        now = self._now()
        if moved is not None:
            connection.execute(
                "UPDATE project_identities SET project_path = ?, updated_at = ? "
                "WHERE project_id = ?",
                (path, now, moved["project_id"]),
            )
            return self._public(
                {**dict(moved), "project_path": path, "updated_at": now}
            )
        item = {
            "project_id": f"project_{uuid4().hex}",
            "project_path": path,
            "portable_key": portable,
            "created_at": now,
            "updated_at": now,
        }
        connection.execute(
            "INSERT INTO project_identities VALUES (?, ?, ?, ?, ?)",
            tuple(item.values()),
        )
        return self._public(item)

    def resolve(self, project_id: str) -> Path | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT project_path FROM project_identities WHERE project_id = ?",
                (str(project_id),),
            ).fetchone()
        return Path(row["project_path"]).resolve() if row is not None else None

    def resolve_portable(self, portable_key: str) -> list[Path]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT project_path FROM project_identities WHERE portable_key = ?",
                (str(portable_key),),
            ).fetchall()
        return [Path(row["project_path"]).resolve() for row in rows]

    @staticmethod
    def _public(item: dict[str, Any]) -> dict[str, Any]:
        return {
            "project_id": str(item["project_id"]),
            "portable_key": item.get("portable_key"),
        }

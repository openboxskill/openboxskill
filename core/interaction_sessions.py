"""Persistent, content-minimizing Browser/Computer page sessions.

Sessions carry an opaque ID, the driver + version they run on, restricted
origin/tab metadata (domain and title only), a profile reference, and the hash
of the last observation evidence. They never store passwords, cookies, page
bodies, or screenshots. Resuming across a restart verifies the driver is still
installed and undrifted, the profile still belongs to this user and machine,
the origin still matches, and the page is reachable — then issues a fresh run
context so stale evidence can never authorize a new action.
"""

from __future__ import annotations

import getpass
import platform
import shutil
import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from threading import RLock
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

from core.interaction_drivers import LOCK_FILE_NAMES, DriverInstallManager

SURFACES = ("browser", "computer")


class SessionError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


def _utcnow() -> str:
    return datetime.now(UTC).isoformat()


def normalize_origin(origin: str) -> str:
    """Reduce an origin to scheme://host[:port]; rejects anything else."""
    try:
        parts = urlsplit(origin.strip())
        port = parts.port
    except ValueError as exc:
        raise ValueError(f"Invalid origin: {origin!r}") from exc
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        raise ValueError(f"Origin must be an http(s) origin: {origin!r}")
    host = parts.hostname.lower()
    default_port = 443 if parts.scheme == "https" else 80
    netloc = host if port in (None, default_port) else f"{host}:{port}"
    return f"{parts.scheme}://{netloc}"


class InteractionSessionStore:
    def __init__(
        self,
        database: str | Path,
        *,
        profiles_root: str | Path,
        drivers: DriverInstallManager,
        process_terminator: Callable[[str], list[str]] | None = None,
        reachability_probe: Callable[[dict[str, Any]], bool] | None = None,
        owner: str | None = None,
        machine: str | None = None,
    ) -> None:
        self.database = Path(database)
        self.database.parent.mkdir(parents=True, exist_ok=True)
        self.profiles_root = Path(profiles_root)
        self.profiles_root.mkdir(parents=True, exist_ok=True)
        self.drivers = drivers
        self._terminator = process_terminator
        self._probe = reachability_probe
        self._owner = owner or getpass.getuser()
        self._machine = machine or platform.node()
        self._lock = RLock()
        self._connection = sqlite3.connect(self.database, check_same_thread=False)
        self._connection.row_factory = sqlite3.Row
        with self._connection:
            self._connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS interaction_profiles (
                    profile_ref TEXT PRIMARY KEY,
                    surface TEXT NOT NULL,
                    driver_id TEXT NOT NULL,
                    thread_id TEXT NOT NULL,
                    local_path TEXT NOT NULL,
                    owner TEXT NOT NULL,
                    machine TEXT NOT NULL,
                    status TEXT NOT NULL,
                    error TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS interaction_sessions (
                    session_id TEXT PRIMARY KEY,
                    surface TEXT NOT NULL,
                    driver_id TEXT NOT NULL,
                    driver_version TEXT,
                    origin TEXT NOT NULL,
                    tab_title TEXT NOT NULL,
                    thread_id TEXT NOT NULL,
                    profile_ref TEXT NOT NULL,
                    last_evidence_hash TEXT,
                    status TEXT NOT NULL,
                    error TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    closed_at TEXT
                );
                CREATE INDEX IF NOT EXISTS ix_interaction_sessions_owner
                ON interaction_sessions(thread_id, surface, status);
                """
            )

    def close(self) -> None:
        with self._lock:
            self._connection.close()

    # -- serialization -----------------------------------------------------
    @staticmethod
    def _public_session(row: dict[str, Any]) -> dict[str, Any]:
        """Public payload: restricted metadata only, never local paths."""
        return {
            "session_id": row["session_id"],
            "surface": row["surface"],
            "driver_id": row["driver_id"],
            "driver_version": row["driver_version"],
            "origin": row["origin"],
            "tab_title": row["tab_title"],
            "thread_id": row["thread_id"],
            "profile_ref": row["profile_ref"],
            "last_evidence_hash": row["last_evidence_hash"],
            "status": row["status"],
            "error": row["error"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "closed_at": row["closed_at"],
        }

    @staticmethod
    def _public_profile(row: dict[str, Any]) -> dict[str, Any]:
        return {
            "profile_ref": row["profile_ref"],
            "surface": row["surface"],
            "driver_id": row["driver_id"],
            "thread_id": row["thread_id"],
            "owner": row["owner"],
            "machine": row["machine"],
            "status": row["status"],
            "error": row["error"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    # -- profiles ------------------------------------------------------------
    def _profile_dir(self, profile_ref: str) -> Path:
        return self.profiles_root / profile_ref

    def _get_profile_row(self, profile_ref: str) -> dict[str, Any]:
        row = self._connection.execute(
            "SELECT * FROM interaction_profiles WHERE profile_ref = ?", (profile_ref,)
        ).fetchone()
        if row is None:
            raise SessionError("profile_not_found", f"Unknown profile: {profile_ref}")
        return dict(row)

    def get_profile(self, profile_ref: str) -> dict[str, Any]:
        with self._lock:
            return self._public_profile(self._get_profile_row(profile_ref))

    def list_profiles(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._connection.execute(
                "SELECT * FROM interaction_profiles ORDER BY created_at, profile_ref"
            ).fetchall()
        return [self._public_profile(dict(row)) for row in rows]

    def _ensure_profile(self, *, surface: str, driver_id: str, thread_id: str) -> dict[str, Any]:
        row = self._connection.execute(
            "SELECT * FROM interaction_profiles WHERE surface = ? AND driver_id = ? "
            "AND thread_id = ? AND status != 'cleared' "
            "ORDER BY created_at DESC LIMIT 1",
            (surface, driver_id, thread_id),
        ).fetchone()
        if row is not None:
            return dict(row)
        profile_ref = f"prof_{uuid4().hex}"
        now = _utcnow()
        local = self._profile_dir(profile_ref)
        local.mkdir(parents=True, exist_ok=True)
        record = {
            "profile_ref": profile_ref,
            "surface": surface,
            "driver_id": driver_id,
            "thread_id": thread_id,
            "local_path": str(local),
            "owner": self._owner,
            "machine": self._machine,
            "status": "active",
            "error": None,
            "created_at": now,
            "updated_at": now,
        }
        with self._lock, self._connection:
            self._connection.execute(
                "INSERT INTO interaction_profiles VALUES (:profile_ref, :surface, "
                ":driver_id, :thread_id, :local_path, :owner, :machine, :status, "
                ":error, :created_at, :updated_at)",
                record,
            )
        return record

    def _write_profile(self, profile_ref: str, **fields: Any) -> None:
        fields["updated_at"] = _utcnow()
        assignments = ", ".join(f"{key} = :{key}" for key in fields)
        fields["profile_ref"] = profile_ref
        with self._lock, self._connection:
            self._connection.execute(
                f"UPDATE interaction_profiles SET {assignments} "
                "WHERE profile_ref = :profile_ref",
                fields,
            )

    # -- sessions -------------------------------------------------------------
    def create_session(
        self,
        *,
        surface: str,
        driver_id: str,
        origin: str,
        thread_id: str,
        tab_title: str = "",
        evidence_hash: str | None = None,
    ) -> dict[str, Any]:
        if surface not in SURFACES:
            raise ValueError(f"Unknown surface: {surface!r}")
        self.drivers.plan(driver_id)
        if self.drivers.plan(driver_id).surface != surface:
            raise ValueError(f"Driver {driver_id!r} does not serve surface {surface!r}")
        normalized = normalize_origin(origin)
        if not thread_id.strip():
            raise ValueError("thread_id is required")
        profile = self._ensure_profile(
            surface=surface, driver_id=driver_id, thread_id=thread_id
        )
        driver_state = self.drivers.state(driver_id)
        session_id = f"sess_{uuid4().hex}"
        now = _utcnow()
        record = {
            "session_id": session_id,
            "surface": surface,
            "driver_id": driver_id,
            "driver_version": driver_state.get("installed_version"),
            "origin": normalized,
            "tab_title": tab_title.strip()[:200],
            "thread_id": thread_id,
            "profile_ref": profile["profile_ref"],
            "last_evidence_hash": evidence_hash,
            "status": "active",
            "error": None,
            "created_at": now,
            "updated_at": now,
            "closed_at": None,
        }
        with self._lock, self._connection:
            self._connection.execute(
                "INSERT INTO interaction_sessions VALUES (:session_id, :surface, "
                ":driver_id, :driver_version, :origin, :tab_title, :thread_id, "
                ":profile_ref, :last_evidence_hash, :status, :error, :created_at, "
                ":updated_at, :closed_at)",
                record,
            )
        return self._public_session(record)

    def _get_session_row(self, session_id: str) -> dict[str, Any]:
        row = self._connection.execute(
            "SELECT * FROM interaction_sessions WHERE session_id = ?", (session_id,)
        ).fetchone()
        if row is None:
            raise SessionError("session_not_found", f"Unknown session: {session_id}")
        return dict(row)

    def get_session(self, session_id: str) -> dict[str, Any]:
        with self._lock:
            return self._public_session(self._get_session_row(session_id))

    def list_sessions(
        self,
        *,
        thread_id: str | None = None,
        surface: str | None = None,
        include_closed: bool = False,
    ) -> list[dict[str, Any]]:
        query = "SELECT * FROM interaction_sessions WHERE 1=1"
        params: list[Any] = []
        if thread_id is not None:
            query += " AND thread_id = ?"
            params.append(thread_id)
        if surface is not None:
            query += " AND surface = ?"
            params.append(surface)
        if not include_closed:
            query += " AND status != 'closed'"
        query += " ORDER BY created_at, session_id"
        with self._lock:
            rows = self._connection.execute(query, params).fetchall()
        return [self._public_session(dict(row)) for row in rows]

    def _write_session(self, session_id: str, **fields: Any) -> None:
        fields["updated_at"] = _utcnow()
        assignments = ", ".join(f"{key} = :{key}" for key in fields)
        fields["session_id"] = session_id
        with self._lock, self._connection:
            self._connection.execute(
                f"UPDATE interaction_sessions SET {assignments} "
                "WHERE session_id = :session_id",
                fields,
            )

    def _terminate(self, subject: str) -> list[str]:
        if self._terminator is None:
            return []
        return list(self._terminator(subject))

    def _remove_lock_files(self, profile_ref: str) -> list[str]:
        directory = self._profile_dir(profile_ref)
        removed: list[str] = []
        if not directory.is_dir():
            return removed
        for name in LOCK_FILE_NAMES:
            for lock in directory.rglob(name):
                lock.unlink(missing_ok=True)
                removed.append(lock.name)
        return removed

    def close_session(self, session_id: str) -> dict[str, Any]:
        with self._lock:
            row = self._get_session_row(session_id)
            if row["status"] == "closed":
                return self._public_session(row)
            try:
                terminated = self._terminate(f"session:{session_id}")
            except Exception as exc:
                self._write_session(session_id, error=f"close failed: {exc}")
                raise SessionError(
                    "close_failed", f"Could not close session processes: {exc}"
                ) from exc
            active_peers = self._connection.execute(
                "SELECT COUNT(*) AS count FROM interaction_sessions "
                "WHERE profile_ref = ? AND status = 'active' AND session_id != ?",
                (row["profile_ref"], session_id),
            ).fetchone()["count"]
            locks = [] if active_peers else self._remove_lock_files(row["profile_ref"])
            self._write_session(
                session_id, status="closed", closed_at=_utcnow(), error=None
            )
        result = self.get_session(session_id)
        result["terminated_processes"] = terminated
        result["removed_lock_files"] = locks
        return result

    # -- cross-restart resume --------------------------------------------------
    def _default_probe(self, session: dict[str, Any]) -> bool:
        return self._profile_dir(session["profile_ref"]).is_dir()

    def resume_session(self, session_id: str, *, origin: str) -> dict[str, Any]:
        """Validate a persisted session and reopen it under a fresh run context.

        A successful resume always returns a new run_id and clears the last
        evidence hash: evidence is indexed by run, so no prior observation can
        authorize an act in the resumed run — a fresh observe is mandatory.
        """
        with self._lock:
            row = self._get_session_row(session_id)
            if row["status"] != "active":
                raise SessionError("session_closed", "Only active sessions can resume")
            driver = self.drivers.verify(row["driver_id"])
            if driver["status"] == "drifted":
                raise SessionError(
                    "driver_drifted", "Driver installation changed since install"
                )
            if driver["status"] != "installed":
                raise SessionError(
                    "driver_unavailable", f"Driver is {driver['status']}, not installed"
                )
            profile = self._get_profile_row(row["profile_ref"])
            if profile["owner"] != self._owner or profile["machine"] != self._machine:
                raise SessionError(
                    "profile_ownership_mismatch",
                    "Profile belongs to a different user or machine",
                )
            try:
                normalized = normalize_origin(origin)
            except ValueError as exc:
                raise SessionError("origin_invalid", str(exc)) from exc
            if normalized != row["origin"]:
                raise SessionError(
                    "origin_mismatch",
                    f"Session is bound to {row['origin']}, not {normalized}",
                )
            probe = self._probe or self._default_probe
            try:
                reachable = bool(probe(self._public_session(row)))
            except Exception:  # noqa: BLE001 - probe boundary
                reachable = False
            if not reachable:
                raise SessionError("page_unreachable", "Persisted page is not reachable")
            run_id = f"run_{uuid4().hex}"
            self._write_session(
                session_id, last_evidence_hash=None, error=None
            )
        return {
            "session_id": session_id,
            "run_id": run_id,
            "surface": row["surface"],
            "driver_id": row["driver_id"],
            "driver_version": driver["installed_version"],
            "origin": row["origin"],
            "profile_ref": row["profile_ref"],
            "observation_required": True,
            "evidence_carried_over": False,
        }

    # -- profile clearing ------------------------------------------------------
    def clear_profile(self, profile_ref: str) -> dict[str, Any]:
        """Terminate processes, remove lock files and profile data; retryable."""
        with self._lock:
            self._get_profile_row(profile_ref)
            self._write_profile(profile_ref, status="clearing", error=None)
            try:
                terminated = self._terminate(f"profile:{profile_ref}")
            except Exception as exc:
                self._write_profile(
                    profile_ref, status="clear_failed", error=f"terminate failed: {exc}"
                )
                raise SessionError(
                    "terminate_failed", f"Could not terminate profile processes: {exc}"
                ) from exc
            try:
                locks = self._remove_lock_files(profile_ref)
                directory = self._profile_dir(profile_ref)
                if directory.is_dir():
                    shutil.rmtree(directory)
                    directory.mkdir(parents=True)
            except OSError as exc:
                self._write_profile(
                    profile_ref, status="clear_failed", error=f"clear failed: {exc}"
                )
                raise SessionError(
                    "clear_failed", f"Could not clear profile data: {exc}"
                ) from exc
            self._write_profile(profile_ref, status="cleared", error=None)
        result = self.get_profile(profile_ref)
        result["terminated_processes"] = terminated
        result["removed_lock_files"] = locks
        return result

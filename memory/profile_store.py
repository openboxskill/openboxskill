"""Versioned, atomic local user-profile storage with value-free audit events."""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from threading import RLock
from typing import Any
from uuid import uuid4

from core.safety.trust import REDACTED, is_secret_key, redact_data

PROFILE_SCHEMA_VERSION = 1
MAX_FIELD_NAME_CHARACTERS = 80
MAX_FIELD_VALUE_BYTES = 100_000


class ProfileConflictError(RuntimeError):
    """The caller edited an older profile revision."""

    def __init__(self, expected: int, actual: int) -> None:
        self.expected = expected
        self.actual = actual
        super().__init__(f"Profile revision changed from {expected} to {actual}")


class ProfileValidationError(ValueError):
    """A profile field is unsafe or cannot be represented locally."""


@dataclass(frozen=True, slots=True)
class ProfileSnapshot:
    values: dict[str, Any]
    revision: int
    status: str = "current"

    def to_dict(self) -> dict[str, Any]:
        return {"profile": self.values, "revision": self.revision, "status": self.status}


class ProfileStore:
    """Preserve portable JSON authority while serializing all mutations."""

    def __init__(self, path: str | Path, events_path: str | Path) -> None:
        self.path = Path(path)
        self.events_path = Path(events_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = RLock()

    def snapshot(self) -> ProfileSnapshot:
        with self._lock:
            snapshot = self._load_unlocked()
            self._reconcile_audit_unlocked(snapshot.revision)
            return snapshot

    def update_field(
        self,
        field: str,
        value: Any,
        *,
        expected_revision: int | None = None,
        actor: str = "user",
    ) -> ProfileSnapshot:
        name = self._validate_field_name(field, reject_secret=True)
        safe_value = self._validate_value(value)
        with self._lock:
            current = self._load_unlocked()
            self._ensure_mutable(current)
            self._check_revision(current.revision, expected_revision)
            if current.values.get(name) == safe_value and name in current.values:
                return ProfileSnapshot(dict(current.values), current.revision, "unchanged")
            values = {**current.values, name: safe_value}
            return self._publish_unlocked(
                current,
                values,
                operation="update",
                fields=[name],
                actor=actor,
            )

    def update_many(
        self,
        values: dict[str, Any],
        *,
        actor: str = "system",
    ) -> ProfileSnapshot:
        """Compatibility merge for trusted internal callers; API uses update_field."""
        sanitized = {}
        for raw_name, value in values.items():
            name = self._validate_field_name(str(raw_name), reject_secret=False)
            sanitized[name] = REDACTED if is_secret_key(name) else self._validate_value(value)
        with self._lock:
            current = self._load_unlocked()
            self._ensure_mutable(current)
            merged = {**current.values, **sanitized}
            if merged == current.values:
                return ProfileSnapshot(dict(current.values), current.revision, "unchanged")
            return self._publish_unlocked(
                current,
                merged,
                operation="merge",
                fields=list(sanitized),
                actor=actor,
            )

    def delete_field(
        self,
        field: str,
        *,
        expected_revision: int | None = None,
        actor: str = "user",
    ) -> ProfileSnapshot:
        name = self._validate_field_name(field, reject_secret=True)
        with self._lock:
            current = self._load_unlocked()
            self._ensure_mutable(current)
            self._check_revision(current.revision, expected_revision)
            if name not in current.values:
                return ProfileSnapshot(dict(current.values), current.revision, "unchanged")
            values = dict(current.values)
            values.pop(name)
            return self._publish_unlocked(
                current,
                values,
                operation="delete",
                fields=[name],
                actor=actor,
            )

    def events(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            events = self._read_events_unlocked()
        return events[-max(1, min(int(limit), 200)) :][::-1]

    def _publish_unlocked(
        self,
        current: ProfileSnapshot,
        values: dict[str, Any],
        *,
        operation: str,
        fields: list[str],
        actor: str,
    ) -> ProfileSnapshot:
        revision = current.revision + 1
        mutation_id = f"profile_{uuid4().hex}"
        safe_fields = ["[sensitive_field]" if is_secret_key(name) else name for name in fields]
        base_event = {
            "event_id": mutation_id,
            "revision": revision,
            "operation": operation,
            "fields": safe_fields,
            "actor": actor,
            "created_at": datetime.now(UTC).isoformat(),
        }
        self._append_event_unlocked({**base_event, "phase": "prepared"})
        self._write_envelope_unlocked(values, revision)
        self._append_event_unlocked(
            {
                **base_event,
                "phase": "committed",
                "committed_at": datetime.now(UTC).isoformat(),
            }
        )
        return ProfileSnapshot(dict(values), revision, "applied")

    def _load_unlocked(self) -> ProfileSnapshot:
        if not self.path.exists():
            return ProfileSnapshot({}, 0)
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return ProfileSnapshot({}, 0, "unavailable")
        if not isinstance(raw, dict):
            return ProfileSnapshot({}, 0, "unavailable")
        if raw.get("schema_version") == PROFILE_SCHEMA_VERSION and isinstance(
            raw.get("values"), dict
        ):
            revision = raw.get("revision", 0)
            return ProfileSnapshot(
                redact_data(raw["values"]),
                max(0, int(revision)) if isinstance(revision, int) else 0,
            )
        return ProfileSnapshot(redact_data(raw), 0, "legacy")

    def _write_envelope_unlocked(self, values: dict[str, Any], revision: int) -> None:
        envelope = {
            "schema_version": PROFILE_SCHEMA_VERSION,
            "revision": revision,
            "values": redact_data(values),
        }
        descriptor, temporary_name = tempfile.mkstemp(
            dir=self.path.parent,
            prefix=f".{self.path.name}.",
            suffix=".tmp",
        )
        temporary = Path(temporary_name)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
                json.dump(
                    envelope,
                    stream,
                    ensure_ascii=False,
                    indent=2,
                    allow_nan=False,
                )
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
        finally:
            temporary.unlink(missing_ok=True)

    def _reconcile_audit_unlocked(self, revision: int) -> None:
        if revision <= 0:
            return
        committed = max(
            (
                int(event.get("revision", 0))
                for event in self._read_events_unlocked()
                if event.get("phase") in {"committed", "recovered_commit"}
            ),
            default=0,
        )
        if committed >= revision:
            return
        self._append_event_unlocked(
            {
                "event_id": f"profile_recovery_{uuid4().hex}",
                "revision": revision,
                "operation": "reconcile",
                "fields": [],
                "actor": "system",
                "phase": "recovered_commit",
                "created_at": datetime.now(UTC).isoformat(),
            }
        )

    def _append_event_unlocked(self, event: dict[str, Any]) -> None:
        with self.events_path.open("a", encoding="utf-8", newline="\n") as stream:
            stream.write(json.dumps(redact_data(event), ensure_ascii=False) + "\n")
            stream.flush()
            os.fsync(stream.fileno())

    def _read_events_unlocked(self) -> list[dict[str, Any]]:
        if not self.events_path.exists():
            return []
        events = []
        for line in self.events_path.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                value = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(value, dict):
                events.append(value)
        return events

    @staticmethod
    def _check_revision(actual: int, expected: int | None) -> None:
        if expected is not None and expected != actual:
            raise ProfileConflictError(expected, actual)

    @staticmethod
    def _ensure_mutable(snapshot: ProfileSnapshot) -> None:
        if snapshot.status == "unavailable":
            raise ProfileValidationError("Existing user profile is unreadable")

    @staticmethod
    def _validate_field_name(field: str, *, reject_secret: bool) -> str:
        name = field.strip()
        if (
            not name
            or len(name) > MAX_FIELD_NAME_CHARACTERS
            or any(character in name for character in ("/", "\\", "\r", "\n", "\0"))
            or name in {"schema_version", "revision", "values"}
        ):
            raise ProfileValidationError("Profile field name is invalid")
        if reject_secret and is_secret_key(name):
            raise ProfileValidationError("Secret fields cannot be stored in the user profile")
        return name

    @staticmethod
    def _validate_value(value: Any) -> Any:
        safe = redact_data(value)
        try:
            encoded = json.dumps(safe, ensure_ascii=False, allow_nan=False).encode()
        except (TypeError, ValueError) as exc:
            raise ProfileValidationError("Profile value must be valid JSON") from exc
        if len(encoded) > MAX_FIELD_VALUE_BYTES:
            raise ProfileValidationError("Profile field value is too large")
        return safe

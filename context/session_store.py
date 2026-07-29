"""Persistent local conversation threads."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock
from typing import Any

from core.safety.trust import redact_data

_SAFE_THREAD_ID = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")


class SessionStore:
    """Store one atomic JSON document per AG-UI thread."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self._lock = Lock()

    def _path(self, thread_id: str) -> Path:
        filename = (
            thread_id
            if _SAFE_THREAD_ID.fullmatch(thread_id)
            else hashlib.sha256(thread_id.encode()).hexdigest()
        )
        return self.root / f"{filename}.json"

    def load(self, thread_id: str) -> dict[str, Any]:
        """Load a thread or return a new empty session."""
        with self._lock:
            return self._load_unlocked(thread_id)

    def _load_unlocked(self, thread_id: str) -> dict[str, Any]:
        path = self._path(thread_id)
        if not path.exists():
            return {
                "thread_id": thread_id,
                "messages": [],
                "state": {},
                "summary": {},
                "updated_at": None,
            }
        return json.loads(path.read_text(encoding="utf-8"))

    def save(
        self,
        thread_id: str,
        messages: list[dict[str, str]],
        state: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Atomically persist messages and task state."""
        with self._lock:
            return self._save_unlocked(thread_id, messages, state)

    def _save_unlocked(
        self,
        thread_id: str,
        messages: list[dict[str, str]],
        state: dict[str, Any] | None,
    ) -> dict[str, Any]:
        existing = self._load_unlocked(thread_id)
        data: dict[str, Any] = {
            "thread_id": thread_id,
            "messages": messages,
            "state": state or {},
            "summary": dict(existing.get("summary") or {}),
            "updated_at": datetime.now(UTC).isoformat(),
        }
        return self._write_unlocked(thread_id, data)

    def _write_unlocked(
        self,
        thread_id: str,
        data: dict[str, Any],
    ) -> dict[str, Any]:
        path = self._path(thread_id)
        temporary = path.with_suffix(".tmp")
        safe_data = redact_data(data)
        temporary.write_text(
            json.dumps(safe_data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        temporary.replace(path)
        return safe_data

    def compare_and_swap_summary(
        self,
        thread_id: str,
        expected_revision: int,
        summary: dict[str, Any],
    ) -> bool:
        """Write a summary only when the stored revision still matches."""
        with self._lock:
            path = self._path(thread_id)
            if not path.exists():
                return False
            data = self._load_unlocked(thread_id)
            current = data.get("summary") or {}
            try:
                revision = int(current.get("revision", 0))
            except (TypeError, ValueError):
                return False
            if revision != expected_revision:
                return False
            data["summary"] = dict(summary)
            data["updated_at"] = datetime.now(UTC).isoformat()
            self._write_unlocked(thread_id, data)
            return True

    def delete(self, thread_id: str) -> bool:
        """Delete the complete session document, including its summary."""
        with self._lock:
            path = self._path(thread_id)
            if not path.exists():
                return False
            path.unlink()
            return True

    def merge_messages(
        self,
        thread_id: str,
        incoming: list[dict[str, str]] | None = None,
    ) -> list[dict[str, str]]:
        """Merge persisted and client messages by stable message ID."""
        with self._lock:
            return self._merge_unlocked(thread_id, incoming)

    def _merge_unlocked(
        self,
        thread_id: str,
        incoming: list[dict[str, str]] | None,
    ) -> list[dict[str, str]]:
        saved = list(self._load_unlocked(thread_id).get("messages", []))
        known_ids = {item.get("id") for item in saved if item.get("id")}
        for item in incoming or []:
            message_id = item.get("id")
            if message_id and message_id in known_ids:
                continue
            saved.append(item)
            if message_id:
                known_ids.add(message_id)
        return saved

    def merge_and_save(
        self,
        thread_id: str,
        incoming: list[dict[str, str]] | None,
        state: dict[str, Any] | None = None,
        *,
        append: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Atomically merge messages and persist one optional appended message."""
        with self._lock:
            messages = self._merge_unlocked(thread_id, incoming)
            if append is not None:
                message_id = append.get("id")
                known_ids = {
                    item.get("id") for item in messages if item.get("id")
                }
                if not message_id or message_id not in known_ids:
                    messages.append(append)
            return self._save_unlocked(thread_id, messages, state)

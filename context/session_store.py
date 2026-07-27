"""Persistent local conversation threads."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock
from typing import Any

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
        path = self._path(thread_id)
        if not path.exists():
            return {
                "thread_id": thread_id,
                "messages": [],
                "state": {},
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
        data = {
            "thread_id": thread_id,
            "messages": messages,
            "state": state or {},
            "updated_at": datetime.now(UTC).isoformat(),
        }
        path = self._path(thread_id)
        temporary = path.with_suffix(".tmp")
        with self._lock:
            temporary.write_text(
                json.dumps(data, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            temporary.replace(path)
        return data

    def merge_messages(
        self,
        thread_id: str,
        incoming: list[dict[str, str]] | None = None,
    ) -> list[dict[str, str]]:
        """Merge persisted and client messages by stable message ID."""
        saved = list(self.load(thread_id).get("messages", []))
        known_ids = {item.get("id") for item in saved if item.get("id")}
        for item in incoming or []:
            message_id = item.get("id")
            if message_id and message_id in known_ids:
                continue
            saved.append(item)
            if message_id:
                known_ids.add(message_id)
        return saved


"""Long-term and in-memory message stores."""

from __future__ import annotations

import json
import re
from pathlib import Path

from .models import Message

_SAFE_NAMESPACE = re.compile(r"^[a-zA-Z0-9_-]+$")


class InMemoryStore:
    def __init__(self) -> None:
        self._messages: dict[str, list[Message]] = {}

    def load(self, namespace: str, limit: int | None = None) -> list[Message]:
        messages = list(self._messages.get(namespace, []))
        return messages[-limit:] if limit is not None else messages

    def append(self, namespace: str, message: Message) -> None:
        self._messages.setdefault(namespace, []).append(message)


class FileMemory:
    """Append-only JSONL memory, separated by agent namespace."""

    def __init__(self, root: str | Path = "memory/data") -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, namespace: str) -> Path:
        if not _SAFE_NAMESPACE.fullmatch(namespace):
            raise ValueError("Memory namespace may contain only letters, numbers, _ and -")
        return self.root / f"{namespace}.jsonl"

    def load(self, namespace: str, limit: int | None = None) -> list[Message]:
        path = self._path(namespace)
        if not path.exists():
            return []
        messages = [
            Message.from_dict(json.loads(line))
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        return messages[-limit:] if limit is not None else messages

    def append(self, namespace: str, message: Message) -> None:
        path = self._path(namespace)
        with path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(message.to_dict(), ensure_ascii=False) + "\n")


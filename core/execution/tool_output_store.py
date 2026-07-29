"""Safe, bounded storage for long tool outputs referenced by opaque IDs."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Lock
from typing import Any, TypedDict
from uuid import uuid4

from context.tokens import TiktokenCounter
from core.safety.approval import redact_sensitive_text

_REFERENCE_PATTERN = re.compile(r"^toolout_[0-9a-f]{32}$")
_SAFE_COMPONENT = re.compile(r"[^A-Za-z0-9_.-]+")


class ToolOutputRef(TypedDict):
    reference_id: str
    token_count: int
    size_bytes: int


class ToolOutputStore:
    """Persist redacted tool output without accepting paths from callers."""

    def __init__(
        self,
        root: str | Path,
        *,
        single_file_max_bytes: int = 10 * 1024 * 1024,
        total_max_bytes: int = 200 * 1024 * 1024,
    ) -> None:
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.index_path = self.root / "index.json"
        self.single_file_max_bytes = single_file_max_bytes
        self.total_max_bytes = total_max_bytes
        self.counter = TiktokenCounter()
        self._lock = Lock()

    def save(self, run_id: str, tool_name: str, content: str) -> ToolOutputRef:
        """Atomically save redacted content and return an opaque reference."""
        safe_content = redact_sensitive_text(content)
        encoded = safe_content.encode("utf-8")
        if len(encoded) > self.single_file_max_bytes:
            raise ValueError("Tool output exceeds the single-file size limit")

        with self._lock:
            index = self._load_index()
            total = 0
            for existing in self.root.rglob("*.txt"):
                safe_existing = self._resolve_inside(existing)
                total += safe_existing.stat().st_size
            if total + len(encoded) > self.total_max_bytes:
                raise ValueError("Tool output store exceeds the total size limit")

            reference_id = f"toolout_{uuid4().hex}"
            run_component = self._safe_run_component(run_id)
            tool_component = self._safe_tool_component(tool_name)
            run_root = self._resolve_inside(self.root / run_component)
            run_root.mkdir(parents=True, exist_ok=True)
            sequence = (
                1
                + sum(
                    1
                    for item in index.values()
                    if item.get("run_component") == run_component
                )
            )
            while (run_root / f"{sequence:03d}-{tool_component}.txt").exists():
                sequence += 1
            target = self._resolve_inside(
                run_root / f"{sequence:03d}-{tool_component}.txt"
            )
            self._atomic_write(target, safe_content)
            index[reference_id] = {
                "relative_path": target.relative_to(self.root).as_posix(),
                "run_component": run_component,
                "tool_name": tool_component,
                "created_at": datetime.now(UTC).isoformat(),
                "size_bytes": len(encoded),
                "token_count": self.counter.count(safe_content),
            }
            try:
                self._write_index(index)
            except Exception:
                target.unlink(missing_ok=True)
                raise
            return {
                "reference_id": reference_id,
                "token_count": int(index[reference_id]["token_count"]),
                "size_bytes": len(encoded),
            }

    def read(
        self,
        reference_id: str,
        offset_tokens: int = 0,
        limit_tokens: int = 800,
    ) -> str:
        """Read one token-bounded page by opaque reference."""
        if not _REFERENCE_PATTERN.fullmatch(reference_id):
            raise ValueError("Invalid tool output reference")
        if offset_tokens < 0:
            raise ValueError("offset_tokens must be non-negative")
        if limit_tokens < 1 or limit_tokens > 8_000:
            raise ValueError("limit_tokens must be between 1 and 8000")
        with self._lock:
            item = self._load_index().get(reference_id)
            if not isinstance(item, dict):
                raise KeyError("Tool output reference not found")
            raw_path = item.get("relative_path")
            if not isinstance(raw_path, str):
                raise TypeError("Tool output index is invalid")
            target = self._resolve_inside(self.root / raw_path)
            content = target.read_text(encoding="utf-8")
        page = self.counter.slice(content, offset_tokens, limit_tokens)
        total = self.counter.count(content)
        end = min(total, offset_tokens + limit_tokens)
        return (
            f"[{reference_id} tokens {offset_tokens}:{end} of {total}]\n"
            f"{page}"
        )

    def prune(self, keep_days: int) -> int:
        """Remove expired indexed outputs and return the number deleted."""
        if keep_days < 1:
            raise ValueError("keep_days must be positive")
        cutoff = datetime.now(UTC) - timedelta(days=keep_days)
        removed = 0
        with self._lock:
            index = self._load_index()
            retained: dict[str, dict[str, Any]] = {}
            for reference_id, item in index.items():
                try:
                    created = datetime.fromisoformat(str(item["created_at"]))
                    if created.tzinfo is None:
                        created = created.replace(tzinfo=UTC)
                    target = self._resolve_inside(
                        self.root / str(item["relative_path"])
                    )
                except (KeyError, TypeError, ValueError):
                    retained[reference_id] = item
                    continue
                if created >= cutoff:
                    retained[reference_id] = item
                    continue
                target.unlink(missing_ok=True)
                removed += 1
            self._write_index(retained)
            for directory in self.root.iterdir():
                if directory.is_dir():
                    try:
                        directory.rmdir()
                    except OSError:
                        pass
        return removed

    def _load_index(self) -> dict[str, dict[str, Any]]:
        if not self.index_path.exists():
            return {}
        try:
            value = json.loads(self.index_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError("Tool output index is unreadable") from exc
        if not isinstance(value, dict):
            raise TypeError("Tool output index is invalid")
        return value

    def _write_index(self, value: dict[str, dict[str, Any]]) -> None:
        self._atomic_write(
            self.index_path,
            json.dumps(value, ensure_ascii=False, indent=2),
        )

    def _atomic_write(self, target: Path, content: str) -> None:
        target = self._resolve_inside(target)
        temporary = target.with_name(f".{target.name}.{uuid4().hex}.tmp")
        try:
            temporary.write_text(content, encoding="utf-8")
            temporary.replace(target)
        finally:
            temporary.unlink(missing_ok=True)

    def _resolve_inside(self, path: Path) -> Path:
        resolved = path.resolve()
        try:
            resolved.relative_to(self.root)
        except ValueError as exc:
            raise ValueError("Tool output path escapes the store root") from exc
        return resolved

    @staticmethod
    def _safe_run_component(run_id: str) -> str:
        if re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", run_id):
            return run_id
        digest = hashlib.sha256(run_id.encode("utf-8")).hexdigest()[:24]
        return f"run-{digest}"

    @staticmethod
    def _safe_tool_component(tool_name: str) -> str:
        slug = _SAFE_COMPONENT.sub("-", tool_name).strip("._-").lower()
        return (slug or "tool")[:80]

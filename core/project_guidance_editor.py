"""Deterministic, concurrency-safe editing for project AGENTS rules."""

from __future__ import annotations

import difflib
import hashlib
import os
import tempfile
from collections import OrderedDict
from pathlib import Path
from threading import Lock
from typing import Any
from uuid import uuid4

from core.project_guidance import GUIDANCE_NAMES, ProjectGuidanceLoader


class GuidanceConflictError(ValueError):
    """The file changed after the caller loaded or previewed it."""


class ProjectGuidanceEditor:
    """Inspect, preview, and atomically replace one project instruction file."""

    def __init__(self, loader: ProjectGuidanceLoader) -> None:
        self.loader = loader
        self._lock = Lock()
        self._proposals: OrderedDict[str, tuple[str, str, str | None, str]] = OrderedDict()

    @staticmethod
    def revision(content: bytes | None) -> str | None:
        return hashlib.sha256(content).hexdigest() if content is not None else None

    @staticmethod
    def normalize_content(content: str) -> str:
        normalized = content.replace("\r\n", "\n").replace("\r", "\n").strip()
        if not normalized:
            raise ValueError("AGENTS rule content cannot be empty")
        encoded = normalized.encode("utf-8")
        if len(encoded) > 32_768:
            raise ValueError("AGENTS rule content exceeds 32768 UTF-8 bytes")
        return f"{normalized}\n"

    @staticmethod
    def target(project: Path, directory: Path, filename: str) -> Path:
        if filename not in GUIDANCE_NAMES:
            raise ValueError("Only AGENTS.md and AGENTS.override.md can be edited")
        project = project.resolve()
        directory = directory.resolve()
        if directory != project and project not in directory.parents:
            raise ValueError("Project guidance directory escapes the selected project")
        target = directory / filename
        # Refuse an existing symlink even if its destination happens to be inside now.
        if target.is_symlink():
            raise ValueError("AGENTS rule symlinks cannot be edited")
        return target

    @staticmethod
    def _read(path: Path) -> bytes | None:
        if not path.exists():
            return None
        if not path.is_file():
            raise ValueError("AGENTS rule target is not a regular file")
        raw = path.read_bytes()
        if len(raw) > 32_768:
            raise ValueError("Existing AGENTS rule exceeds the editable size limit")
        return raw

    def inspect(self, path: Path) -> dict[str, Any]:
        raw = self._read(path)
        return {
            "path": str(path),
            "exists": raw is not None,
            "content": raw.decode("utf-8", errors="replace") if raw is not None else "",
            "sha256": self.revision(raw),
        }

    def preview(
        self,
        path: Path,
        content: str,
        expected_sha256: str | None,
        thread_id: str,
    ) -> dict[str, Any]:
        normalized = self.normalize_content(content)
        current = self._read(path)
        current_revision = self.revision(current)
        if current_revision != expected_sha256:
            raise GuidanceConflictError("AGENTS rule changed; reload before previewing")
        old_text = current.decode("utf-8", errors="replace") if current else ""
        relative_name = path.name
        patch = "".join(
            difflib.unified_diff(
                old_text.splitlines(keepends=True),
                normalized.splitlines(keepends=True),
                fromfile=f"a/{relative_name}",
                tofile=f"b/{relative_name}",
            )
        )
        after_revision = self.revision(normalized.encode("utf-8"))
        proposal_token = f"guidance_preview_{uuid4().hex}"
        with self._lock:
            self._proposals[proposal_token] = (
                str(path.resolve()), thread_id, expected_sha256, after_revision or ""
            )
            while len(self._proposals) > 256:
                self._proposals.popitem(last=False)
        return {
            "path": str(path),
            "exists": current is not None,
            "before_sha256": current_revision,
            "after_sha256": after_revision,
            "changed": old_text != normalized,
            "diff": patch,
            "content": normalized,
            "preview_token": proposal_token,
        }

    def apply(
        self,
        path: Path,
        content: str,
        expected_sha256: str | None,
        thread_id: str,
        preview_token: str,
    ) -> dict[str, Any]:
        normalized = self.normalize_content(content)
        with self._lock:
            proposal = self._proposals.get(preview_token)
            proposed_after = self.revision(normalized.encode("utf-8"))
            if proposal != (
                str(path.resolve()), thread_id, expected_sha256, proposed_after or ""
            ):
                raise GuidanceConflictError(
                    "AGENTS edit is not the content reviewed in the latest diff"
                )
            current = self._read(path)
            before = self.revision(current)
            if before != expected_sha256:
                raise GuidanceConflictError("AGENTS rule changed; reload before applying")
            encoded = normalized.encode("utf-8")
            after = self.revision(encoded)
            if current == encoded:
                self._proposals.pop(preview_token, None)
                return {
                    "path": str(path),
                    "before_sha256": before,
                    "after_sha256": after,
                    "changed": False,
                }
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary_name: str | None = None
            try:
                with tempfile.NamedTemporaryFile(
                    mode="wb", dir=path.parent, prefix=f".{path.name}.", delete=False
                ) as temporary:
                    temporary.write(encoded)
                    temporary.flush()
                    os.fsync(temporary.fileno())
                    temporary_name = temporary.name
                os.replace(temporary_name, path)
                temporary_name = None
            finally:
                if temporary_name is not None:
                    Path(temporary_name).unlink(missing_ok=True)
            self.loader.invalidate(path)
            self._proposals.pop(preview_token, None)
            return {
                "path": str(path),
                "before_sha256": before,
                "after_sha256": after,
                "changed": True,
                "_before_content": current,
                "_after_content": encoded,
            }

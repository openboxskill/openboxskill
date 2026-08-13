"""Load Codex-compatible hierarchical project instructions safely."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from threading import Lock

GUIDANCE_NAMES = ("AGENTS.override.md", "AGENTS.md")


@dataclass(frozen=True, slots=True)
class GuidanceDocument:
    """One bounded instruction file and its provenance."""

    path: str
    content: str
    truncated: bool = False


class ProjectGuidanceLoader:
    """Resolve global and project-local AGENTS files from broad to specific."""

    def __init__(
        self,
        *,
        global_directory: str | Path | None = None,
        max_file_bytes: int = 32_768,
        max_total_bytes: int = 65_536,
        max_files: int = 16,
    ) -> None:
        self.global_directory = (
            Path(global_directory).expanduser().resolve()
            if global_directory is not None
            else (Path.home() / ".codex").resolve()
        )
        self.max_file_bytes = max(1, max_file_bytes)
        self.max_total_bytes = max(1, max_total_bytes)
        self.max_files = max(1, max_files)
        self._cache: dict[Path, tuple[tuple[int, int], str, bool]] = {}
        self._cache_lock = Lock()

    def load(self, project_root: str | Path, current_directory: str | Path) -> list[GuidanceDocument]:
        """Return global then root-to-leaf guidance; nearer files appear later."""
        root = Path(project_root).expanduser().resolve()
        current = Path(current_directory).expanduser().resolve()
        if current != root and root not in current.parents:
            raise ValueError("Project guidance directory escapes the selected project")

        candidates: list[tuple[Path, Path]] = []
        global_candidate = self._instruction_in(self.global_directory)
        if global_candidate is not None:
            candidates.append((global_candidate, self.global_directory))

        relative = current.relative_to(root)
        directories = [root]
        cursor = root
        for part in relative.parts:
            cursor /= part
            directories.append(cursor)
        for directory in directories:
            candidate = self._instruction_in(directory)
            if candidate is not None:
                candidates.append((candidate, root))

        documents: list[GuidanceDocument] = []
        remaining = self.max_total_bytes
        for candidate, boundary in candidates[: self.max_files]:
            if remaining <= 0:
                break
            resolved = candidate.resolve()
            if resolved.parent != boundary and boundary not in resolved.parents:
                continue
            content, truncated = self._read(candidate, min(self.max_file_bytes, remaining))
            if not content:
                continue
            consumed = len(content.encode("utf-8"))
            remaining -= consumed
            documents.append(
                GuidanceDocument(
                    path=str(candidate.resolve()),
                    content=content,
                    truncated=truncated,
                )
            )
        return documents

    @staticmethod
    def render(documents: list[GuidanceDocument]) -> str:
        """Render explicit provenance and precedence without granting authority."""
        sections = []
        for index, document in enumerate(documents, start=1):
            suffix = "（已截断）" if document.truncated else ""
            sections.append(
                f"### 规则 {index}: {document.path}{suffix}\n{document.content}"
            )
        return "\n\n".join(sections)

    def invalidate(self, path: str | Path | None = None) -> None:
        """Drop cached rule text after an explicit editor write."""
        with self._cache_lock:
            if path is None:
                self._cache.clear()
            else:
                self._cache.pop(Path(path).expanduser().resolve(), None)

    @staticmethod
    def _instruction_in(directory: Path) -> Path | None:
        for name in GUIDANCE_NAMES:
            candidate = directory / name
            if candidate.is_file():
                return candidate
        return None

    def _read(self, path: Path, limit: int) -> tuple[str, bool]:
        try:
            stat = path.stat()
        except OSError:
            return "", False
        signature = (stat.st_mtime_ns, stat.st_size)
        with self._cache_lock:
            cached = self._cache.get(path)
        if cached is not None and cached[0] == signature:
            content, file_truncated = cached[1], cached[2]
        else:
            try:
                raw = path.read_bytes()
            except OSError:
                return "", False
            file_truncated = len(raw) > self.max_file_bytes
            raw = raw[: self.max_file_bytes]
            content = raw.decode("utf-8", errors="replace").strip()
            with self._cache_lock:
                self._cache[path] = (signature, content, file_truncated)
        encoded = content.encode("utf-8")
        total_truncated = len(encoded) > limit
        if total_truncated:
            content = encoded[:limit].decode("utf-8", errors="ignore").strip()
        return content, file_truncated or total_truncated

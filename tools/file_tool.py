"""Sandboxed text file operations for trusted Agent workflows."""

from __future__ import annotations

import shutil
from pathlib import Path


class FileTool:
    """Read and write text files beneath explicitly authorized roots."""

    _PROTECTED_FRAGMENTS = ("credential", "secret", "api_key", "apikey")
    _PROTECTED_NAMES = frozenset(
        {
            "checkpoints.sqlite",
            "checkpoints.sqlite-shm",
            "checkpoints.sqlite-wal",
            "mempalace_inbox",
            "mempalace_outbox",
            "qdrant",
            "sessions",
            "tool_outputs",
        }
    )

    def __init__(
        self,
        workspace: str | Path = ".",
        *,
        allowed_roots: list[str | Path] | None = None,
    ) -> None:
        self.workspace = Path(workspace).resolve()
        self.allowed_roots = [
            Path(root).expanduser().resolve()
            for root in (allowed_roots or [self.workspace])
        ]
        if self.workspace not in self.allowed_roots:
            self.allowed_roots.insert(0, self.workspace)

    def _resolve(self, relative_path: str) -> Path:
        supplied = Path(relative_path).expanduser()
        path = (supplied if supplied.is_absolute() else self.workspace / supplied).resolve()
        root = next(
            (
                candidate
                for candidate in self.allowed_roots
                if path == candidate or candidate in path.parents
            ),
            None,
        )
        if root is None:
            roots = ", ".join(str(item) for item in self.allowed_roots)
            raise PermissionError(
                f"需要目录权限：{path.parent}。当前已授权目录：{roots}"
            )
        relative_parts = path.relative_to(root).parts
        if self._is_protected(relative_parts):
            raise ValueError("Protected secrets and runtime state cannot be accessed")
        return path

    @classmethod
    def _is_protected(cls, parts: tuple[str, ...]) -> bool:
        for part in parts:
            folded = part.casefold()
            if (
                folded == ".git"
                or folded.startswith(".env")
                or folded in cls._PROTECTED_NAMES
                or any(
                    fragment in folded
                    for fragment in cls._PROTECTED_FRAGMENTS
                )
            ):
                return True
        return False

    def read_text(self, relative_path: str) -> str:
        """Read a UTF-8 file inside the workspace."""
        return self._resolve(relative_path).read_text(encoding="utf-8")

    def write_text(self, relative_path: str, content: str) -> str:
        """Write a UTF-8 file inside the workspace and return its path."""
        path = self._resolve(relative_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return str(path)

    def list_files(self, relative_path: str = ".", limit: int = 500) -> list[str]:
        """List files recursively inside a workspace directory."""
        root = self._resolve(relative_path)
        safe_limit = max(1, min(int(limit), 1000))
        files: list[str] = []
        for path in root.rglob("*"):
            if not path.is_file():
                continue
            try:
                resolved = self._resolve(str(path))
            except (PermissionError, ValueError):
                continue
            files.append(str(resolved))
            if len(files) >= safe_limit:
                files.append(
                    f"[结果已限制为 {safe_limit} 项，请指定更小目录继续查询]"
                )
                break
        return files

    def delete_path(self, path: str, recursive: bool = False) -> str:
        """Delete one exact authorized file or directory."""
        target = self._resolve(path)
        if target in self.allowed_roots or target == self.workspace:
            raise ValueError("An authorized root or workspace cannot be deleted")
        if not target.exists():
            raise FileNotFoundError(target)
        if target.is_dir():
            if recursive:
                shutil.rmtree(target)
            else:
                target.rmdir()
        else:
            target.unlink()
        return f"deleted: {target}"

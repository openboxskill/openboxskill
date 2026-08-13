"""Sandboxed text file operations for trusted Agent workflows."""

from __future__ import annotations

import hashlib
import os
import shutil
from pathlib import Path

from capabilities.permission_rules import PermissionRules


class FileTool:
    """Read and write text files beneath explicitly authorized roots."""

    _GENERATED_DIRECTORIES = frozenset(
        {
            "__pycache__",
            ".mypy_cache",
            ".pytest_cache",
            ".ruff_cache",
            ".venv",
            ".mempalace-venv",
            ".gradle",
            ".gradle-bootstrap",
            ".kotlin",
            "build",
            "dist",
            "htmlcov",
            "node_modules",
            "release",
        }
    )
    _GENERATED_SUFFIXES = frozenset({".pyc", ".pyo"})
    _PROTECTED_FRAGMENTS = (
        "credential",
        "secret",
        "api_key",
        "apikey",
        "private_key",
        "access_token",
        "refresh_token",
    )
    _PROTECTED_NAMES = frozenset(
        {
            "checkpoints.sqlite",
            "checkpoints.sqlite-shm",
            "checkpoints.sqlite-wal",
            ".aws",
            ".azure",
            ".gcloud",
            "gcloud",
            ".netrc",
            ".npmrc",
            ".pypirc",
            ".ssh",
            "authorized_keys",
            "credentials",
            "credentials.json",
            "id_dsa",
            "id_ecdsa",
            "id_ed25519",
            "id_rsa",
            "known_hosts",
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
        permission_rules: PermissionRules | None = None,
    ) -> None:
        self.workspace = Path(workspace).resolve()
        self.allowed_roots = [
            Path(root).expanduser().resolve()
            for root in (allowed_roots or [self.workspace])
        ]
        if self.workspace not in self.allowed_roots:
            self.allowed_roots.insert(0, self.workspace)
        self.permission_rules = permission_rules or PermissionRules(self.allowed_roots)

    def _resolve(
        self,
        relative_path: str,
        operation: str = "read",
        *,
        enforce_rules: bool = True,
    ) -> Path:
        supplied = Path(relative_path).expanduser()
        candidate = supplied if supplied.is_absolute() else self.workspace / supplied
        lexical_path = Path(os.path.abspath(candidate))
        path = candidate.resolve()
        lexical_root = next(
            (
                item
                for item in self.allowed_roots
                if lexical_path == item or item in lexical_path.parents
            ),
            None,
        )
        resolved_root = next(
            (
                item
                for item in self.allowed_roots
                if path == item or item in path.parents
            ),
            None,
        )
        if lexical_root is None or resolved_root is None:
            roots = ", ".join(str(item) for item in self.allowed_roots)
            raise PermissionError(
                f"需要目录权限：{path.parent}。当前已授权目录：{roots}"
            )
        lexical_parts = lexical_path.relative_to(lexical_root).parts
        resolved_parts = path.relative_to(resolved_root).parts
        if self._is_protected(lexical_parts) or self._is_protected(resolved_parts):
            raise ValueError("Protected secrets and runtime state cannot be accessed")
        if enforce_rules:
            self.permission_rules.check_path(lexical_path, operation)
            self.permission_rules.check_path(path, operation)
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

    def write_text(self, relative_path: str, content: str) -> dict[str, object]:
        """Write a UTF-8 file and return hashes suitable for an action receipt."""
        path = self._resolve(relative_path, "write")
        before_hash = self._sha256(path) if path.is_file() else None
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return {
            "success": True,
            "output": str(path),
            "changed_paths": [str(path)],
            "metadata": {
                "before_sha256": before_hash,
                "after_sha256": self._sha256(path),
            },
        }

    @classmethod
    def _is_generated_directory(cls, name: str) -> bool:
        folded = name.casefold()
        return (
            folded in cls._GENERATED_DIRECTORIES
            or folded.startswith(("build-", "dist-", "gradle-"))
        )

    def list_files(
        self,
        relative_path: str = ".",
        limit: int = 500,
        *,
        include_generated: bool = False,
    ) -> list[str]:
        """List files recursively, pruning generated content unless requested."""
        root = self._resolve(relative_path, enforce_rules=False)
        self.permission_rules.check_path(root, "read")
        safe_limit = max(1, min(int(limit), 1000))
        files: list[str] = []
        for directory, names, filenames in os.walk(root, topdown=True):
            relative_parts = Path(directory).relative_to(root).parts
            permitted_names = []
            for name in sorted(names):
                if self._is_protected((*relative_parts, name)) or (
                    not include_generated and self._is_generated_directory(name)
                ):
                    continue
                try:
                    self.permission_rules.check_path(Path(directory, name), "read")
                except PermissionError:
                    continue
                permitted_names.append(name)
            names[:] = permitted_names
            for filename in sorted(filenames):
                if not include_generated and Path(filename).suffix.casefold() in (
                    self._GENERATED_SUFFIXES
                ):
                    continue
                path = Path(directory, filename)
                try:
                    resolved = self._resolve(str(path))
                except (PermissionError, ValueError):
                    continue
                files.append(str(resolved))
                if len(files) >= safe_limit:
                    files.append(
                        f"[结果已限制为 {safe_limit} 项，请指定更小目录继续查询]"
                    )
                    return files
        return files

    def delete_path(self, path: str, recursive: bool = False) -> dict[str, object]:
        """Delete one exact authorized file or directory."""
        target = self._resolve(path, "delete")
        if target in self.allowed_roots or target == self.workspace:
            raise ValueError("An authorized root or workspace cannot be deleted")
        if not target.exists():
            raise FileNotFoundError(target)
        was_directory = target.is_dir()
        before_hash = self._sha256(target) if target.is_file() else None
        if was_directory:
            if recursive:
                shutil.rmtree(target)
            else:
                target.rmdir()
        else:
            target.unlink()
        return {
            "success": True,
            "output": f"deleted: {target}",
            "changed_paths": [str(target)],
            "metadata": {
                "before_sha256": before_hash,
                "after_sha256": None,
                "was_directory": was_directory,
            },
        }

    @staticmethod
    def _sha256(path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

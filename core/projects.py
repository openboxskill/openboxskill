"""Safe project discovery and compact project-context rendering."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from core.project_identities import ProjectIdentityStore

PROJECT_MARKERS = (
    ".git",
    "pyproject.toml",
    "package.json",
    "requirements.txt",
    "Cargo.toml",
    "go.mod",
    "pom.xml",
)
IGNORED_NAMES = {
    ".git",
    ".idea",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".venv",
    "__pycache__",
    "build",
    "dist",
    "node_modules",
    "release",
    "venv",
}
SECRET_NAMES = {".env", ".env.local", ".env.production"}


class ProjectCatalog:
    """Expose authorized projects without leaking arbitrary filesystem paths."""

    def __init__(
        self,
        roots: list[str | Path],
        runtime_workspace: str | Path,
        identity_store: ProjectIdentityStore | None = None,
    ) -> None:
        self.roots = [Path(item).expanduser().resolve() for item in roots]
        self.runtime_workspace = Path(runtime_workspace).resolve()
        self.identity_store = identity_store

    def projects(self) -> list[dict[str, Any]]:
        candidates = {self.runtime_workspace}
        for root in self.roots:
            if not root.is_dir():
                continue
            containers = [root]
            for name in ("Desktop", "Documents", "Projects", "workspace"):
                container = root / name
                if container.is_dir():
                    containers.append(container)
            for container in containers:
                if self._looks_like_project(container):
                    candidates.add(container)
                try:
                    candidates.update(
                        item.resolve()
                        for item in container.iterdir()
                        if item.is_dir()
                        and not item.name.startswith(".")
                        and item.name not in IGNORED_NAMES
                        and self._looks_like_project(item)
                    )
                except OSError:
                    continue
        authorized = [
            path
            for path in sorted(candidates, key=lambda item: (item.name.casefold(), str(item)))
            if self._authorized(path)
        ]
        identities = (
            self.identity_store.get_or_create_many(authorized)
            if self.identity_store is not None
            else {}
        )
        host_id = self.identity_store.host_id() if self.identity_store is not None else None
        return [
            {
                "name": path.name,
                "path": str(path),
                "kind": self._project_kind(path),
                "current": path == self.runtime_workspace,
                **identities.get(str(path), {}),
                **({"project_host_id": host_id} if host_id else {}),
            }
            for path in authorized
        ]

    def tree(
        self,
        project_path: str | None,
        relative_path: str = ".",
        *,
        project_id: str | None = None,
        portable_key: str | None = None,
        project_host_id: str | None = None,
    ) -> dict[str, Any]:
        project = self.resolve_project(
            project_path=project_path,
            project_id=project_id,
            portable_key=portable_key,
            project_host_id=project_host_id,
        )
        target = self._resolve_inside(project, relative_path)
        if not target.is_dir():
            raise ValueError("Project tree path is not a directory")
        entries = []
        try:
            children = sorted(
                target.iterdir(),
                key=lambda item: (not item.is_dir(), item.name.casefold()),
            )
        except OSError as exc:
            raise ValueError(f"Cannot read project directory: {target}") from exc
        for child in children:
            if child.name in IGNORED_NAMES or child.name in SECRET_NAMES:
                continue
            try:
                is_dir = child.is_dir()
                size = None if is_dir else child.stat().st_size
            except OSError:
                continue
            relative = child.relative_to(project).as_posix()
            entries.append(
                {
                    "name": child.name,
                    "path": relative,
                    "type": "directory" if is_dir else "file",
                    "size": size,
                }
            )
            if len(entries) >= 250:
                break
        return {
            "project": {
                "name": project.name,
                "path": str(project),
                **(
                    self.identity_store.get_or_create(project)
                    if self.identity_store is not None
                    else {}
                ),
                **(
                    {"project_host_id": self.identity_store.host_id()}
                    if self.identity_store is not None
                    else {}
                ),
            },
            "relative_path": target.relative_to(project).as_posix() or ".",
            "entries": entries,
            "truncated": len(entries) >= 250,
        }

    def normalize_context(self, value: dict[str, Any] | None) -> dict[str, Any]:
        if not value or not (
            value.get("project_path")
            or value.get("project_id")
            or value.get("portable_key")
        ):
            return {}
        project = self.resolve_project(
            project_path=value.get("project_path"),
            project_id=value.get("project_id"),
            portable_key=value.get("portable_key"),
            project_host_id=value.get("project_host_id"),
        )
        current = self._resolve_inside(project, str(value.get("relative_path") or "."))
        if not current.is_dir():
            raise ValueError("Selected project directory does not exist")
        selected: list[str] = []
        for item in list(value.get("selected_files") or [])[:20]:
            target = self._resolve_inside(project, str(item))
            if target.is_file() and target.name not in SECRET_NAMES:
                selected.append(target.relative_to(project).as_posix())
        normalized = {
            "project_name": project.name,
            "project_path": str(project),
            "relative_path": current.relative_to(project).as_posix() or ".",
            "selected_files": selected,
        }
        if self.identity_store is not None:
            normalized.update(self.identity_store.get_or_create(project))
            normalized["project_host_id"] = self.identity_store.host_id()
        source_project_path = value.get("source_project_path")
        source_project_id = value.get("source_project_id")
        if source_project_path or source_project_id:
            source_project = self.resolve_project(
                project_path=source_project_path,
                project_id=source_project_id,
                portable_key=value.get("source_portable_key"),
                project_host_id=value.get("source_project_host_id"),
            )
            normalized["source_project_path"] = str(source_project)
            if self.identity_store is not None:
                source_identity = self.identity_store.get_or_create(source_project)
                normalized["source_project_id"] = source_identity["project_id"]
                normalized["source_portable_key"] = source_identity["portable_key"]
                normalized["source_project_host_id"] = self.identity_store.host_id()
        worktree_id = str(value.get("worktree_id") or "").strip()
        if worktree_id:
            normalized["worktree_id"] = worktree_id[:200]
        return normalized

    def resolve_project(
        self,
        *,
        project_path: Any = None,
        project_id: Any = None,
        portable_key: Any = None,
        project_host_id: Any = None,
    ) -> Path:
        """Resolve an opaque checkout ID first, retaining path compatibility."""
        if project_id:
            if self.identity_store is None:
                raise ValueError("Project identities are unavailable")
            local_host_id = self.identity_store.host_id()
            external_reference = bool(
                project_host_id and str(project_host_id) != local_host_id
            )
            if external_reference:
                resolved = self.identity_store.resolve_external(
                    str(project_host_id), str(project_id), str(portable_key) if portable_key else None
                )
                if resolved is None:
                    raise ValueError(
                        "External project identity requires explicit local binding"
                    )
            else:
                resolved = self.identity_store.resolve(str(project_id))
            if resolved is None:
                raise ValueError("Unknown project identity")
            project = self.validate_project(str(resolved))
            if (
                project_path
                and not external_reference
                and self.validate_project(str(project_path)) != project
            ):
                raise ValueError("Project identity and path refer to different checkouts")
            identity = self.identity_store.get_or_create(project)
            if portable_key and identity.get("portable_key") != str(portable_key):
                raise ValueError("Project identity and portable key do not match")
            return project
        if project_path:
            return self.validate_project(str(project_path))
        if portable_key:
            if self.identity_store is None:
                raise ValueError("Project identities are unavailable")
            # Ensure all currently discoverable checkouts have identity rows.
            self.projects()
            matches = [
                item for item in self.identity_store.resolve_portable(str(portable_key))
                if item.is_dir() and self._authorized(item)
            ]
            if len(matches) != 1:
                raise ValueError(
                    "Portable project identity is missing or ambiguous; select a checkout"
                )
            return matches[0]
        raise ValueError("Project identity or path is required")

    @staticmethod
    def render_context(value: dict[str, Any]) -> str:
        if not value:
            return ""
        files = value.get("selected_files") or []
        file_text = "、".join(files) if files else "未指定"
        return (
            "\n\n[当前项目上下文]\n"
            f"项目：{value['project_name']}\n"
            f"项目根目录：{value['project_path']}\n"
            f"当前目录：{value['relative_path']}\n"
            f"用户选中的文件：{file_text}\n"
            "执行文件、命令或 Codex/Kimi 任务时，以该项目根目录或当前目录作为 "
            "working_directory；不得猜测其他同名项目。"
        )

    def validate_project(self, supplied: str) -> Path:
        project = Path(supplied).expanduser().resolve()
        if not project.is_dir() or not self._authorized(project):
            raise ValueError("Project is outside authorized roots")
        return project

    def _authorized(self, path: Path) -> bool:
        return any(path == root or root in path.parents for root in self.roots)

    @staticmethod
    def _resolve_inside(project: Path, supplied: str) -> Path:
        relative = Path(supplied)
        target = (relative if relative.is_absolute() else project / relative).resolve()
        if target != project and project not in target.parents:
            raise ValueError("Project path escapes the selected project")
        return target

    @staticmethod
    def _looks_like_project(path: Path) -> bool:
        return any((path / marker).exists() for marker in PROJECT_MARKERS)

    @staticmethod
    def _project_kind(path: Path) -> str:
        if (path / "pyproject.toml").is_file() or (path / "requirements.txt").is_file():
            return "Python"
        if (path / "package.json").is_file():
            return "Node"
        if (path / "Cargo.toml").is_file():
            return "Rust"
        if (path / "go.mod").is_file():
            return "Go"
        return "Project"

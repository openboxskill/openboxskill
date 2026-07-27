"""Safe project discovery and compact project-context rendering."""

from __future__ import annotations

from pathlib import Path
from typing import Any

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
    ) -> None:
        self.roots = [Path(item).expanduser().resolve() for item in roots]
        self.runtime_workspace = Path(runtime_workspace).resolve()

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
        return [
            {
                "name": path.name,
                "path": str(path),
                "kind": self._project_kind(path),
                "current": path == self.runtime_workspace,
            }
            for path in sorted(candidates, key=lambda item: (item.name.casefold(), str(item)))
            if self._authorized(path)
        ]

    def tree(self, project_path: str, relative_path: str = ".") -> dict[str, Any]:
        project = self.validate_project(project_path)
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
            "project": {"name": project.name, "path": str(project)},
            "relative_path": target.relative_to(project).as_posix() or ".",
            "entries": entries,
            "truncated": len(entries) >= 250,
        }

    def normalize_context(self, value: dict[str, Any] | None) -> dict[str, Any]:
        if not value or not value.get("project_path"):
            return {}
        project = self.validate_project(str(value["project_path"]))
        current = self._resolve_inside(project, str(value.get("relative_path") or "."))
        if not current.is_dir():
            raise ValueError("Selected project directory does not exist")
        selected: list[str] = []
        for item in list(value.get("selected_files") or [])[:20]:
            target = self._resolve_inside(project, str(item))
            if target.is_file() and target.name not in SECRET_NAMES:
                selected.append(target.relative_to(project).as_posix())
        return {
            "project_name": project.name,
            "project_path": str(project),
            "relative_path": current.relative_to(project).as_posix() or ".",
            "selected_files": selected,
        }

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

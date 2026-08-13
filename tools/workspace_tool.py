"""Controlled project command execution without a shell."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from capabilities.permission_rules import PermissionRules


class ProjectCommandTool:
    """Run commands inside authorized directories using a selected permission mode."""

    def __init__(
        self,
        workspace: str | Path,
        timeout: int = 90,
        *,
        allowed_roots: list[str | Path] | None = None,
        mode: str = "controlled",
        permission_rules: PermissionRules | None = None,
    ) -> None:
        self.workspace = Path(workspace).resolve()
        self.timeout = timeout
        self.allowed_roots = [
            Path(root).expanduser().resolve()
            for root in (allowed_roots or [self.workspace])
        ]
        self.mode = mode
        self.permission_rules = permission_rules or PermissionRules(self.allowed_roots)

    def run(
        self,
        program: str,
        arguments: list[str],
        working_directory: str | None = None,
    ) -> dict[str, object]:
        """Execute one validated project command and return a structured result."""
        if self.mode == "off":
            raise PermissionError("命令执行权限已关闭，请在天机阁申请授权")
        cwd = Path(working_directory or self.workspace).expanduser().resolve()
        if not any(cwd == root or root in cwd.parents for root in self.allowed_roots):
            raise PermissionError(f"需要目录权限：{cwd}")
        self.permission_rules.check_path(cwd, "execute")
        executable = program.casefold()
        secret_markers = (".env", "credential", "secret", "api_key", "apikey")
        if any(
            marker in argument.casefold()
            for argument in arguments
            for marker in secret_markers
        ):
            raise PermissionError("Credential and secret targets require direct user handling")
        if self.mode == "full":
            if not program.strip():
                raise ValueError("Program is required")
            command = [program, *arguments]
        elif executable == "python":
            self._validate_paths(arguments, cwd)
            self._validate_python(arguments, cwd)
            command = ["python", *arguments]
        elif executable == "git":
            if not arguments or arguments[0] not in {"status", "diff", "log", "show"}:
                raise ValueError("Only read-only git status/diff/log/show are allowed")
            self._validate_paths(arguments, cwd)
            command = ["git", *arguments]
        else:
            raise ValueError("Allowed programs: python, git")
        self.permission_rules.check_command(program, arguments)
        completed = subprocess.run(
            command,
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=self.timeout,
            shell=False,
            check=False,
            env=self._scrubbed_environment(),
        )
        output = f"{completed.stdout}{completed.stderr}".strip()
        bounded_output = output[:12_000]
        return {
            "success": completed.returncode == 0,
            "exit_code": completed.returncode,
            "output": bounded_output,
            "error": bounded_output if completed.returncode else None,
            "changed_paths": [],
            "metadata": {
                "program": program,
                "working_directory": str(cwd),
                "output_truncated": len(output) > len(bounded_output),
            },
        }

    def _validate_python(self, arguments: list[str], cwd: Path) -> None:
        if not arguments:
            raise ValueError("Python arguments are required")
        if arguments[:2] in (
            ["-m", "pytest"],
            ["-m", "ruff"],
            ["-m", "compileall"],
        ):
            return
        if arguments[0] in {"-c", "-", "-m"}:
            raise ValueError("Arbitrary Python code and modules are blocked")
        script = (cwd / arguments[0]).resolve()
        if (
            script.suffix.casefold() != ".py"
            or not any(script == root or root in script.parents for root in self.allowed_roots)
            or not script.is_file()
        ):
            raise ValueError("Python script must be an existing .py file in an authorized directory")

    def _validate_paths(self, arguments: list[str], cwd: Path) -> None:
        """Reject explicit command paths that escape the authorized roots."""
        for argument in arguments:
            candidate = argument.split("=", 1)[-1] if "=" in argument else argument
            candidate = candidate.removeprefix("@")
            supplied = Path(candidate).expanduser()
            looks_like_path = (
                supplied.is_absolute()
                or candidate.startswith((".", "~"))
                or "/" in candidate
                or "\\" in candidate
            )
            if not looks_like_path:
                continue
            path = (supplied if supplied.is_absolute() else cwd / supplied).resolve()
            if not any(path == root or root in path.parents for root in self.allowed_roots):
                raise PermissionError(f"Command path requires directory permission: {path}")
            self.permission_rules.check_path(path, "execute")

    @staticmethod
    def _scrubbed_environment() -> dict[str, str]:
        """Remove credentials from generic child commands."""
        markers = ("API_KEY", "TOKEN", "SECRET", "PASSWORD", "CREDENTIAL")
        return {
            key: value
            for key, value in os.environ.items()
            if not any(marker in key.upper() for marker in markers)
        }

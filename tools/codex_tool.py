"""Optional bridge to the locally authenticated Codex CLI."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from time import monotonic

from core.execution.cancellation import AgentRunCancelled, cancellation_requested


def _subprocess_window_kwargs() -> dict[str, int]:
    """Prevent Codex CLI tasks from opening a console window on Windows."""
    if sys.platform == "win32":
        return {"creationflags": subprocess.CREATE_NO_WINDOW}
    return {}


class CodexTool:
    """Delegate an explicitly requested coding task to Codex."""

    def __init__(
        self,
        workspace: str | Path,
        timeout: int = 600,
        *,
        allowed_roots: list[str | Path] | None = None,
        executable: str | Path | None = None,
    ) -> None:
        requested_executable = executable
        resolved_executable = self.resolve_executable(executable)
        if resolved_executable is None:
            raise RuntimeError("Codex CLI is not installed")
        self.executable = str(resolved_executable)
        self._explicit_executable = (
            str(Path(requested_executable).expanduser().resolve())
            if requested_executable
            else None
        )
        self.workspace = Path(workspace).resolve()
        self.allowed_roots = [
            Path(root).expanduser().resolve()
            for root in (allowed_roots or [self.workspace])
        ]
        self.timeout = timeout

    @classmethod
    def resolve_executable(
        cls,
        explicit: str | Path | None = None,
    ) -> Path | None:
        """Prefer the current Codex desktop runtime over an old PATH install."""
        configured = explicit or os.environ.get("BIGBOX_CODEX_EXECUTABLE")
        if configured:
            candidate = Path(configured).expanduser()
            if candidate.is_file():
                return candidate.resolve()
        bundled_candidates = [
            Path.home() / ".codex" / "plugins" / ".plugin-appserver" / "codex.exe",
            *(
                Path.home()
                / "AppData"
                / "Local"
                / "OpenAI"
                / "Codex"
                / "bin"
            ).glob("*/codex.exe"),
        ]
        available_bundled = [
            candidate for candidate in bundled_candidates if candidate.is_file()
        ]
        if available_bundled:
            return max(
                available_bundled,
                key=lambda candidate: candidate.stat().st_mtime_ns,
            ).resolve()
        path_executable = shutil.which("codex")
        return Path(path_executable).resolve() if path_executable else None

    @classmethod
    def is_available(cls) -> bool:
        return cls.resolve_executable() is not None

    def execute(
        self,
        instruction: str,
        working_directory: str | None = None,
    ) -> str:
        """Run one ephemeral Codex task in workspace-write sandbox mode."""
        target = Path(working_directory or self.workspace).expanduser().resolve()
        if not target.is_dir():
            raise ValueError(f"Codex working directory does not exist: {target}")
        if not any(target == root or root in target.parents for root in self.allowed_roots):
            raise PermissionError(f"Codex requires directory authorization: {target}")
        if self._explicit_executable is None:
            refreshed = self.resolve_executable()
            if refreshed is not None:
                self.executable = str(refreshed)
        process = subprocess.Popen(
            [
                self.executable,
                "exec",
                "--ephemeral",
                "--skip-git-repo-check",
                "--sandbox",
                "workspace-write",
                "--color",
                "never",
                "--json",
                "--cd",
                str(target),
                instruction,
            ],
            cwd=target,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            shell=False,
            **_subprocess_window_kwargs(),
        )
        started = monotonic()
        while True:
            if cancellation_requested():
                process.terminate()
                try:
                    process.communicate(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.communicate()
                raise AgentRunCancelled("Codex 任务已停止")
            if monotonic() - started >= self.timeout:
                process.terminate()
                try:
                    process.communicate(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.communicate()
                raise subprocess.TimeoutExpired(
                    [self.executable, "exec"],
                    self.timeout,
                )
            try:
                stdout, stderr = process.communicate(timeout=0.25)
                break
            except subprocess.TimeoutExpired:
                continue
        completed = SimpleCompletedProcess(process.returncode, stdout, stderr)
        events = []
        final_text = ""
        usage: dict[str, int] = {}
        for line in completed.stdout.splitlines():
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            events.append(event)
            if event.get("type") == "item.completed":
                item = event.get("item", {})
                if item.get("type") == "agent_message":
                    final_text = str(item.get("text", ""))
            if event.get("type") == "turn.completed":
                usage = event.get("usage") or {}
        if completed.returncode != 0:
            output = f"{completed.stdout}{completed.stderr}".strip()
            raise RuntimeError(
                f"Codex exited with code {completed.returncode}\n{output[-16_000:]}"
            )
        return json.dumps(
            {
                "exit_code": 0,
                "result": final_text or events[-1:] or "Codex completed",
                "usage": usage,
            },
            ensure_ascii=False,
        )


class SimpleCompletedProcess:
    """Small internal result shape used after cancellable Popen communication."""

    def __init__(self, returncode: int, stdout: str, stderr: str) -> None:
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr

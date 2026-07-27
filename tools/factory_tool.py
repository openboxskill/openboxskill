"""Factory Droid CLI bridge for delegated coding tasks."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path


def _subprocess_window_kwargs() -> dict[str, int]:
    """Prevent Droid and its MCP child processes from opening a console."""
    if sys.platform == "win32":
        return {"creationflags": subprocess.CREATE_NO_WINDOW}
    return {}


class FactoryDroidTool:
    """Run Factory Droid Exec with bounded autonomy and structured output."""

    def __init__(
        self,
        workspace: str | Path,
        *,
        api_key: str | None = None,
        model: str | None = None,
        autonomy: str = "low",
        timeout: int = 300,
    ) -> None:
        executable = shutil.which("droid")
        if executable is None:
            raise RuntimeError("Factory Droid CLI is not installed")
        if autonomy not in {"low", "medium"}:
            raise ValueError("Factory autonomy must be low or medium")
        self.executable = executable
        self.workspace = Path(workspace).resolve()
        self.api_key = api_key
        self.model = model
        self.autonomy = autonomy
        self.timeout = timeout

    @staticmethod
    def is_available() -> bool:
        return shutil.which("droid") is not None

    def execute(self, instruction: str) -> str:
        """Run one Factory Droid task and return its structured result."""
        command = [
            self.executable,
            "exec",
            "--output-format",
            "json",
            "--auto",
            self.autonomy,
            "--cwd",
            str(self.workspace),
        ]
        if self.model:
            command.extend(["--model", self.model])
        command.append(instruction)
        environment = os.environ.copy()
        if self.api_key:
            environment["FACTORY_API_KEY"] = self.api_key
        completed = subprocess.run(
            command,
            cwd=self.workspace,
            env=environment,
            capture_output=True,
            text=True,
            timeout=self.timeout,
            shell=False,
            check=False,
            **_subprocess_window_kwargs(),
        )
        if completed.returncode != 0:
            error = completed.stderr.strip() or completed.stdout.strip()
            return f"exit_code={completed.returncode}\n{error[-12_000:]}"
        try:
            payload = json.loads(completed.stdout)
        except json.JSONDecodeError:
            return f"exit_code=0\n{completed.stdout[-12_000:]}"
        return json.dumps(
            {
                "exit_code": 0,
                "result": payload.get("result", payload),
                "session_id": payload.get("session_id"),
                "duration_ms": payload.get("duration_ms"),
                "usage": payload.get("usage") or payload.get("token_usage"),
            },
            ensure_ascii=False,
        )

"""Kimi Code CLI bridge for delegated engineering tasks."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path


class KimiCodeTool:
    """Run the locally authenticated Kimi Code CLI with bounded permissions."""

    def __init__(
        self,
        workspace: str | Path,
        *,
        model: str | None = None,
        timeout: int = 300,
    ) -> None:
        executable = shutil.which("kimi")
        if executable is None:
            raise RuntimeError("Kimi Code CLI is not installed")
        self.executable = executable
        self.workspace = Path(workspace).resolve()
        self.model = model
        self.timeout = timeout

    @staticmethod
    def is_available() -> bool:
        """Return whether the Kimi Code executable is available."""
        return shutil.which("kimi") is not None

    def execute(self, instruction: str, allow_edits: bool = False) -> str:
        """Run one Kimi prompt task with an explicit read-only policy by default."""
        effective_instruction = instruction
        if not allow_edits:
            effective_instruction = (
                "这是只读分析任务。禁止创建、修改、移动或删除任何文件；"
                "只检查现有内容并返回分析结果。\n\n"
                f"{instruction}"
            )
        command = [
            self.executable,
            "--prompt",
            effective_instruction,
            "--output-format",
            "text",
        ]
        if self.model:
            command.extend(["--model", self.model])
        completed = subprocess.run(
            command,
            cwd=self.workspace,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=self.timeout,
            shell=False,
            check=False,
        )
        output = (completed.stdout or "").strip()
        if completed.returncode != 0:
            error = (completed.stderr or "").strip() or output
            return f"exit_code={completed.returncode}\n{error[-12_000:]}"
        return f"exit_code=0\n{output[-12_000:]}"

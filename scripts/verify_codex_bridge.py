"""Run a small, read-only end-to-end check of the local Codex bridge."""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools.codex_tool import CodexTool


def main() -> None:
    tool = CodexTool(ROOT, timeout=90, allowed_roots=[Path.home()])
    print(f"executable={tool.executable}", flush=True)
    result = tool.execute(
        "Read-only check: reply with exactly CODEX_BRIDGE_OK. Do not edit files.",
        working_directory=str(ROOT),
    )
    print(result, flush=True)


if __name__ == "__main__":
    main()

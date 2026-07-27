"""JSON bridge executed by the isolated MemPalace Python environment."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

# Direct execution places this directory first on sys.path, where memory.py can
# shadow a package named memory. Resolve imports from the project parent.
if __package__ in {None, ""}:
    bridge_directory = Path(__file__).resolve().parent
    sys.path = [
        item
        for item in sys.path
        if Path(item or ".").resolve() != bridge_directory
    ]
    sys.path.insert(0, str(bridge_directory.parent))


def execute(request: dict[str, Any]) -> dict[str, Any]:
    """Execute one MemoryStack operation and return JSON-safe data."""
    from mempalace.layers import MemoryStack

    stack = MemoryStack(palace_path=request.get("palace_path"))
    operation = request["operation"]
    if operation == "status":
        return {"ok": True, "result": stack.status()}
    if operation == "wake_up":
        return {
            "ok": True,
            "result": stack.wake_up(wing=request.get("wing")),
        }
    if operation == "search":
        from mempalace.config import MempalaceConfig
        from mempalace.searcher import search_memories

        palace_path = request.get("palace_path") or str(MempalaceConfig().palace_path)
        response = search_memories(
            query=request["query"],
            palace_path=palace_path,
            wing=request.get("wing"),
            room=request.get("room"),
            n_results=request.get("limit", 5),
        )
        if error := response.get("error"):
            raise RuntimeError(error)
        return {"ok": True, "result": response.get("results", [])}
    raise ValueError(f"Unsupported operation: {operation}")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--request", required=True, help="Path to a JSON request")
    args = parser.parse_args()
    request = json.loads(Path(args.request).read_text(encoding="utf-8"))
    try:
        response = execute(request)
    except Exception as exc:  # noqa: BLE001 - bridge must serialize dependency failures
        response = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    # ASCII-safe transport avoids Windows pipe code-page disagreements. JSON
    # decoding restores the original Unicode text in the Bigbox process.
    print(json.dumps(response, ensure_ascii=True))
    return 0 if response["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

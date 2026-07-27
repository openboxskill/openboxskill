"""Load user-editable Agent persona prompts from the runtime directory."""

from __future__ import annotations

import sys
from pathlib import Path

PROMPT_FILES = {
    "manager_agent": "soul.md",
    "knowledge_agent": "knowledge_agent.md",
    "work_agent": "work_agent.md",
    "creative_agent": "creative_agent.md",
}


def load_agent_prompt(
    agent_name: str,
    fallback: str,
    *,
    prompt_root: str | Path | None = None,
) -> str:
    """Return the runtime Markdown prompt, or the built-in prompt when absent."""
    filename = PROMPT_FILES.get(agent_name, f"{agent_name}.md")
    candidates: list[Path] = []
    if prompt_root is not None:
        candidates.append(Path(prompt_root).expanduser())
    else:
        candidates.append(Path.cwd())
        if getattr(sys, "frozen", False):
            candidates.append(Path(sys.executable).resolve().parent)
        candidates.append(Path(__file__).resolve().parents[1])

    seen: set[Path] = set()
    for root in candidates:
        path = (root / filename).resolve()
        if path in seen:
            continue
        seen.add(path)
        try:
            content = path.read_text(encoding="utf-8").strip()
        except (OSError, UnicodeError):
            continue
        if content:
            return content
    return fallback

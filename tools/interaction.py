"""Local metadata for browser and computer interaction tools."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Literal

from langchain_core.tools import BaseTool

InteractionSurface = Literal["browser", "computer"]
InteractionKind = Literal["observe", "navigate", "act"]
_METADATA_KEY = "bigbox_interaction"


@dataclass(frozen=True, slots=True)
class InteractionSpec:
    surface: InteractionSurface
    kind: InteractionKind
    operation: str
    sensitive: bool = False


def set_interaction_spec(tool: BaseTool, spec: InteractionSpec) -> BaseTool:
    metadata = dict(tool.metadata or {})
    metadata[_METADATA_KEY] = asdict(spec)
    tool.metadata = metadata
    return tool


def get_interaction_spec(tool: BaseTool | None) -> InteractionSpec | None:
    if tool is None:
        return None
    raw = (tool.metadata or {}).get(_METADATA_KEY)
    if not isinstance(raw, dict):
        return None
    try:
        return InteractionSpec(
            surface=raw["surface"],
            kind=raw["kind"],
            operation=str(raw["operation"]),
            sensitive=bool(raw.get("sensitive", False)),
        )
    except (KeyError, TypeError, ValueError):
        return None


def infer_interaction_spec(name: str) -> InteractionSpec | None:
    normalized = name.casefold().replace("-", "_")
    computer_markers = ("computer", "mouse", "keyboard", "screen", "desktop")
    browser_markers = ("browser", "page", "navigate", "url", "tab", "dom")
    surface: InteractionSurface | None = None
    if any(marker in normalized for marker in computer_markers):
        surface = "computer"
    elif any(marker in normalized for marker in browser_markers):
        surface = "browser"
    if surface is None:
        return None
    observe = ("screenshot", "snapshot", "observe", "inspect", "accessibility", "content")
    navigate = ("navigate", "goto", "open_url", "open_page", "new_tab")
    actions = (
        "click", "type", "fill", "press", "select", "submit", "drag",
        "mouse", "keyboard", "upload", "download", "scroll",
    )
    if any(marker in normalized for marker in observe):
        return InteractionSpec(surface, "observe", normalized)
    if any(marker in normalized for marker in navigate):
        return InteractionSpec(surface, "navigate", normalized)
    if any(marker in normalized for marker in actions):
        sensitive = any(
            marker in normalized
            for marker in ("type", "fill", "submit", "upload", "download", "keyboard")
        )
        return InteractionSpec(surface, "act", normalized, sensitive)
    return None

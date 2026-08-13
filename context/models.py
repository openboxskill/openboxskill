"""Typed context values passed from storage to Agents."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(slots=True)
class ContextStats:
    """Diagnostics describing what entered the final prompt."""

    budget: int
    used: int = 0
    truncated: bool = False
    layers: dict[str, int] = field(default_factory=dict)
    layer_tokens: dict[str, int] = field(default_factory=dict)
    dropped_layers: list[str] = field(default_factory=list)
    token_estimator: str = "unknown"
    provenance: dict[str, list[str]] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "budget": self.budget,
            "used": self.used,
            "truncated": self.truncated,
            "layers": self.layers,
            "layer_tokens": self.layer_tokens,
            "dropped_layers": self.dropped_layers,
            "token_estimator": self.token_estimator,
            "provenance": self.provenance,
        }


@dataclass(slots=True)
class ContextBundle:
    """All candidate context layers for one Agent run."""

    thread_id: str
    recent_messages: list[dict[str, str]] = field(default_factory=list)
    user_profile: dict[str, Any] = field(default_factory=dict)
    task_state: dict[str, Any] = field(default_factory=dict)
    foundational_memory: str = ""
    session_summary: dict[str, Any] = field(default_factory=dict)
    long_term_memories: list[dict[str, Any]] = field(default_factory=list)
    knowledge: list[dict[str, str]] = field(default_factory=list)
    tool_results: list[dict[str, Any]] = field(default_factory=list)
    project_guidance: str = ""
    goal: dict[str, Any] = field(default_factory=dict)
    rendered: str = ""
    stats: ContextStats = field(default_factory=lambda: ContextStats(budget=0))

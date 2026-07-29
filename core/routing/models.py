"""Public data contracts shared by deterministic and model-assisted routing."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, Field

TaskType = Literal[
    "conversation",
    "research",
    "coding",
    "writing",
    "analysis",
    "automation",
]


@dataclass(frozen=True, slots=True)
class RouteDecision:
    """Auditable routing result."""

    task_type: TaskType
    agent_name: str
    reason: str


class LLMRouteDecision(BaseModel):
    """Strict model-produced classification; agent identity remains code-owned."""

    task_type: TaskType
    confidence: float = Field(ge=0.0, le=1.0)
    reason: str = Field(min_length=1, max_length=200)


@dataclass(frozen=True, slots=True)
class RouteOutcome:
    """Selected route plus shadow evidence suitable for events and checkpoints."""

    selected: RouteDecision
    rule: RouteDecision
    llm: RouteDecision | None
    llm_confidence: float | None
    configured_mode: str
    effective_mode: str
    agreement: bool | None
    fallback_reason: str = ""

    def observation(self) -> dict[str, object]:
        return {
            "configured_mode": self.configured_mode,
            "effective_mode": self.effective_mode,
            "agreement": self.agreement,
            "llm_confidence": self.llm_confidence,
            "fallback_reason": self.fallback_reason,
            "rule": {
                "task_type": self.rule.task_type,
                "agent": self.rule.agent_name,
                "reason": self.rule.reason,
            },
            "llm": (
                {
                    "task_type": self.llm.task_type,
                    "agent": self.llm.agent_name,
                    "reason": self.llm.reason,
                }
                if self.llm
                else None
            ),
        }

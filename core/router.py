"""Compatibility imports for the routing package.

New code should import from :mod:`core.routing`. This module remains available
through the 0.8 release line so integrations can migrate without a flag day.
"""

from core.routing import (
    DEFAULT_AGENT_MAP,
    DEFAULT_KEYWORDS,
    FOLLOW_UP_MARKERS,
    AdaptiveRouter,
    AgentRouter,
    FollowUpPolicy,
    LLMRouteDecision,
    RouteDecision,
    RouteOutcome,
    TaskType,
)

__all__ = [
    "DEFAULT_AGENT_MAP",
    "DEFAULT_KEYWORDS",
    "FOLLOW_UP_MARKERS",
    "AdaptiveRouter",
    "AgentRouter",
    "FollowUpPolicy",
    "LLMRouteDecision",
    "RouteDecision",
    "RouteOutcome",
    "TaskType",
]

"""Core orchestration components."""

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .graph import AgentGraph

__all__ = ["AgentGraph", "build_graph"]


def __getattr__(name: str) -> Any:
    """Load graph exports lazily to avoid Agent/Core import cycles."""
    if name in __all__:
        from .graph import AgentGraph, build_graph

        return {"AgentGraph": AgentGraph, "build_graph": build_graph}[name]
    raise AttributeError(name)

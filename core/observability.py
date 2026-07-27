"""Run-scoped, non-persistent collaborators for graph execution."""

from __future__ import annotations

from collections.abc import Callable
from contextvars import ContextVar, Token
from dataclasses import dataclass
from typing import Any

from core.approval import ApprovalBroker


@dataclass(frozen=True, slots=True)
class RunContext:
    """Objects that belong to one live run and must not enter graph state."""

    run_id: str
    conversation_thread_id: str
    checkpoint_thread_id: str
    progress_callback: Callable[[dict[str, Any]], None] | None
    approval_broker: ApprovalBroker | None


_current_context: ContextVar[RunContext | None] = ContextVar(
    "bigbox_run_context",
    default=None,
)


def bind_run_context(context: RunContext) -> Token[RunContext | None]:
    """Bind runtime-only collaborators in the current execution context."""
    return _current_context.set(context)


def current_run_context() -> RunContext | None:
    """Return the live run context, if execution is inside AgentGraph."""
    return _current_context.get()


def reset_run_context(token: Token[RunContext | None]) -> None:
    """Restore the prior run context."""
    _current_context.reset(token)

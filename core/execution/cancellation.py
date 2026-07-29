"""Cooperative cancellation shared by graph, model and long-running tools."""

from __future__ import annotations

from contextvars import ContextVar, Token
from threading import Event

_current_event: ContextVar[Event | None] = ContextVar(
    "bigbox_cancellation_event",
    default=None,
)


class AgentRunCancelled(RuntimeError):
    """Raised when the user stops an active Agent run."""


def bind_cancellation(event: Event | None) -> Token[Event | None]:
    return _current_event.set(event)


def reset_cancellation(token: Token[Event | None]) -> None:
    _current_event.reset(token)


def cancellation_requested() -> bool:
    event = _current_event.get()
    return bool(event and event.is_set())


def raise_if_cancelled() -> None:
    if cancellation_requested():
        raise AgentRunCancelled("任务已由用户停止")

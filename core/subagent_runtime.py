"""Run-local child identity for safe collaboration tools."""

from __future__ import annotations

from contextvars import ContextVar, Token
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class SubagentRuntimeContext:
    parent_run_id: str
    thread_id: str
    sender_subagent_id: str | None
    authority: dict


_current: ContextVar[SubagentRuntimeContext | None] = ContextVar(
    "bigbox_subagent_runtime", default=None
)


def bind_subagent_context(
    context: SubagentRuntimeContext,
) -> Token[SubagentRuntimeContext | None]:
    return _current.set(context)


def current_subagent_context() -> SubagentRuntimeContext | None:
    return _current.get()


def reset_subagent_context(token: Token[SubagentRuntimeContext | None]) -> None:
    _current.reset(token)

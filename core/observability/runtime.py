"""Run-scoped, non-persistent collaborators for graph execution."""

from __future__ import annotations

from collections.abc import Callable
from contextvars import ContextVar, Token
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock
from typing import Any

from core.safety.approval import ApprovalBroker


class RunEventEmitter:
    """Enrich and serialize every event emitted by one live run."""

    def __init__(
        self,
        run_id: str,
        callback: Callable[[dict[str, Any]], None] | None,
    ) -> None:
        self.run_id = run_id
        self.callback = callback
        self._sequence = 0
        self._lock = Lock()

    def emit(self, event: dict[str, Any]) -> None:
        """Emit one immutable envelope; observer failures never stop execution."""
        with self._lock:
            self._sequence += 1
            enriched = {
                **event,
                "schema_version": 1,
                "run_id": self.run_id,
                "sequence": self._sequence,
                "timestamp": datetime.now(UTC).isoformat(),
            }
        if self.callback is None:
            return
        try:
            self.callback(enriched)
        except Exception:  # noqa: BLE001 - observers cannot break execution
            return


@dataclass(frozen=True, slots=True)
class RunContext:
    """Objects that belong to one live run and must not enter graph state."""

    run_id: str
    conversation_thread_id: str
    checkpoint_thread_id: str
    event_emitter: RunEventEmitter
    approval_broker: ApprovalBroker | None
    working_directory: Path | None = None

    @property
    def progress_callback(self) -> Callable[[dict[str, Any]], None]:
        """Compatibility alias while agents still accept a callback."""
        return self.event_emitter.emit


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

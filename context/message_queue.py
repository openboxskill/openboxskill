"""Thread-safe per-session FIFO message queue and active-run ownership."""

from collections import deque
from collections.abc import Callable
from datetime import UTC, datetime
from threading import Lock
from typing import Any, TypeVar

T = TypeVar("T")


class MessageQueueMutationBusy(RuntimeError):
    """Raised when a long-lived session metadata mutation owns the session."""


class MessageQueue:
    """Keep queued messages and active-run state isolated by session ID."""

    def __init__(self) -> None:
        self._messages: dict[str, deque[dict[str, Any]]] = {}
        self._active: set[str] = set()
        self._mutating: set[str] = set()
        self._lock = Lock()

    def begin_run(self, session_id: str) -> None:
        """Mark a session as owning an active run."""
        with self._lock:
            if session_id in self._mutating:
                raise MessageQueueMutationBusy(
                    f"Session {session_id!r} is being mutated"
                )
            self._active.add(session_id)

    def begin_run_if_idle(self, session_id: str) -> bool:
        """Atomically claim an idle session for a run."""
        with self._lock:
            if session_id in self._active or session_id in self._mutating:
                return False
            self._active.add(session_id)
            return True

    def begin_mutation_if_idle(self, session_id: str) -> bool:
        """Atomically reserve an idle session for a longer metadata mutation."""
        with self._lock:
            if (
                session_id in self._active
                or session_id in self._mutating
                or self._messages.get(session_id)
            ):
                return False
            self._mutating.add(session_id)
            return True

    def end_mutation(self, session_id: str) -> None:
        """Release a metadata-mutation reservation."""
        with self._lock:
            self._mutating.discard(session_id)

    def is_mutating(self, session_id: str) -> bool:
        with self._lock:
            return session_id in self._mutating

    def mutate_if_idle(self, session_id: str, mutation: Callable[[], T]) -> T | None:
        """Run one short metadata mutation atomically against run/queue claims."""
        with self._lock:
            if (
                session_id in self._active
                or session_id in self._mutating
                or self._messages.get(session_id)
            ):
                return None
            return mutation()

    def is_active(self, session_id: str) -> bool:
        with self._lock:
            return session_id in self._active

    def enqueue(self, session_id: str, message: dict[str, Any]) -> int:
        """Append one message and return its one-based queue position."""
        with self._lock:
            if session_id in self._mutating:
                raise MessageQueueMutationBusy(
                    f"Session {session_id!r} is being mutated"
                )
            queued = dict(message)
            queued.setdefault("queued_at", datetime.now(UTC).isoformat())
            messages = self._messages.setdefault(session_id, deque())
            messages.append(queued)
            return len(messages)

    def finish_run(self, session_id: str) -> dict[str, Any] | None:
        """Advance to the next queued message or release the session."""
        with self._lock:
            messages = self._messages.get(session_id)
            if messages:
                next_message = messages.popleft()
                if not messages:
                    self._messages.pop(session_id, None)
                return next_message
            self._active.discard(session_id)
            return None

    def restore_and_release(
        self,
        session_id: str,
        message: dict[str, Any],
    ) -> None:
        """Put a popped message back at the head and release active ownership."""
        with self._lock:
            self._messages.setdefault(session_id, deque()).appendleft(dict(message))
            self._active.discard(session_id)

    def peek(self, session_id: str) -> list[dict[str, Any]]:
        """Return a snapshot without consuming queued messages."""
        with self._lock:
            return [dict(item) for item in self._messages.get(session_id, ())]

    def size(self, session_id: str) -> int:
        with self._lock:
            return len(self._messages.get(session_id, ()))

    def clear(self, session_id: str) -> int:
        """Remove queued messages while leaving an active run untouched."""
        with self._lock:
            messages = self._messages.pop(session_id, None)
            return 0 if messages is None else len(messages)

"""Pure helpers for translating Bigbox output to AG-UI payloads."""

from __future__ import annotations

import asyncio
from collections import deque
from typing import Any

from ag_ui.core import (
    CustomEvent,
    RunStartedEvent,
    StepFinishedEvent,
    StepStartedEvent,
    TextMessageContentEvent,
    TextMessageEndEvent,
    TextMessageStartEvent,
)
from ag_ui.encoder import EventEncoder

_CRITICAL_EVENT_TYPES = {
    "_workflow_finished",
    "approval_required",
    "approval_resolved",
    "run_failed",
    "run_summary",
    "assistant_message_started",
    "assistant_delta",
    "assistant_message_finished",
}


class SseEventBuffer:
    """Bound ordinary progress while preserving every safety-critical event."""

    def __init__(self, max_events: int) -> None:
        if max_events < 1:
            raise ValueError("max_events must be positive")
        self.max_events = max_events
        self._events: deque[dict[str, Any]] = deque()
        self._ordinary_size = 0
        self._ready = asyncio.Event()

    @property
    def ordinary_size(self) -> int:
        return self._ordinary_size

    def offer(self, event: dict[str, Any]) -> None:
        """Offer from the owning event loop without ever blocking a callback."""
        event_type = str(event.get("type", "progress"))
        if event_type in _CRITICAL_EVENT_TYPES:
            self._events.append(event)
        elif self._ordinary_size < self.max_events:
            self._events.append(event)
            self._ordinary_size += 1
        else:
            for index in range(len(self._events) - 1, -1, -1):
                queued = self._events[index]
                if queued.get("type") == event_type:
                    self._events[index] = event
                    break
        self._ready.set()

    async def get(self) -> dict[str, Any]:
        """Return events in offer order while tracking the bounded ordinary subset."""
        while True:
            await self._ready.wait()
            if self._events:
                event = self._events.popleft()
                if str(event.get("type", "progress")) not in _CRITICAL_EVENT_TYPES:
                    self._ordinary_size -= 1
                if not self._events:
                    self._ready.clear()
                return event
            self._ready.clear()


def encode_graph_event(
    encoder: EventEncoder,
    event: dict[str, Any],
    *,
    thread_id: str,
    run_id: str,
    parent_run_id: str | None,
) -> str:
    """Convert one authoritative Graph event without making business decisions."""
    event_type = event.get("type")
    if event_type == "run_started":
        output = RunStartedEvent(
            thread_id=thread_id,
            run_id=run_id,
            parent_run_id=parent_run_id,
        )
    elif event_type == "node_started":
        output = StepStartedEvent(step_name=event["node"])
    elif event_type == "node_finished":
        output = StepFinishedEvent(step_name=event["node"])
    elif event_type == "route_decided":
        output = CustomEvent(
            name="bigbox.routing",
            value={**event, "selected_agent": event["agent"]},
        )
    elif event_type == "plan_ready":
        output = CustomEvent(name="bigbox.plan", value=event["plan"])
    elif event_type == "verification_completed":
        output = CustomEvent(name="bigbox.verification", value=event)
    elif event_type == "assistant_message_started":
        output = TextMessageStartEvent(
            message_id=event["message_id"],
            role="assistant",
            name=event.get("agent"),
        )
    elif event_type == "assistant_delta":
        output = TextMessageContentEvent(
            message_id=event["message_id"],
            delta=event["delta"],
        )
    elif event_type == "assistant_message_finished":
        output = TextMessageEndEvent(message_id=event["message_id"])
    else:
        event_name = {
            "approval_required": "bigbox.approval_request",
            "approval_resolved": "bigbox.approval_resolved",
        }.get(str(event_type), "bigbox.progress")
        output = CustomEvent(name=event_name, value=event)
    return encoder.encode(output)

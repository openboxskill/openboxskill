"""Pure helpers for translating Bigbox output to AG-UI payloads."""

from __future__ import annotations

from typing import Any

from ag_ui.core import (
    CustomEvent,
    RunStartedEvent,
    StepFinishedEvent,
    StepStartedEvent,
)
from ag_ui.encoder import EventEncoder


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
    else:
        event_name = {
            "approval_required": "bigbox.approval_request",
            "approval_resolved": "bigbox.approval_resolved",
        }.get(str(event_type), "bigbox.progress")
        output = CustomEvent(name=event_name, value=event)
    return encoder.encode(output)


def _text_chunks(text: str, size: int = 48):
    """Split final text into readable AG-UI deltas."""
    for index in range(0, len(text), size):
        yield text[index : index + size]

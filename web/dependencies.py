"""Application services and stable Web serialization helpers."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ag_ui.core import RunAgentInput

from attachments.store import AttachmentStore
from capabilities.manager import CapabilityManager
from config.settings import Settings
from context.message_queue import MessageQueue
from core.automation_wake import WindowsAutomationWake
from core.green_bottle import GreenBottleService
from core.guidance_sync import GuidanceSyncService
from core.model_runtime import ModelCapabilityMonitor
from core.project_guidance import ProjectGuidanceLoader
from core.project_profiles import ProjectProfileStore
from core.projects import ProjectCatalog
from web.runtime import RunRegistry, RuntimeContainer


@dataclass(slots=True)
class AppServices:
    settings: Settings
    env_path: Path
    container: RuntimeContainer
    attachment_store: AttachmentStore
    capability_manager: CapabilityManager
    project_catalog: ProjectCatalog
    run_registry: RunRegistry
    green_bottle: GreenBottleService
    message_queue: MessageQueue
    project_profiles: ProjectProfileStore
    guidance_loader: ProjectGuidanceLoader
    guidance_sync: GuidanceSyncService
    model_monitor: ModelCapabilityMonitor
    automation_wake: WindowsAutomationWake


def _serialize_state(state: dict[str, Any]) -> dict[str, Any]:
    """Return the stable public response shape used by the browser."""
    return {
        "manager": state["manager_result"],
        "routing": {
            "task_type": state["task_type"],
            "selected_agent": state["selected_agent"],
            "reason": state["route_reason"],
            "observation": state.get("route_observation", {}),
        },
        "memory_hits": len(state.get("memory_context", [])),
        "context_stats": state.get("context_stats", {}),
        "autonomy": {
            "plan": state.get("execution_plan", {}),
            "iteration": state.get("iteration", 0),
            "trace": state.get("execution_trace", []),
            "verification": state.get("verification", {}),
        },
        "goal": state.get("goal", {}),
        "collaboration_mode": state.get("collaboration_mode", "build"),
        "output": state["final_result"],
    }


def _latest_user_text(payload: RunAgentInput) -> str:
    """Extract the latest plain-text user message from an AG-UI request."""
    for message in reversed(payload.messages):
        if message.role == "user" and isinstance(message.content, str):
            return message.content.strip()
    return ""


def _plain_messages(payload: RunAgentInput) -> list[dict[str, str]]:
    """Convert AG-UI text messages into the persistent session shape."""
    return [
        {
            "id": message.id,
            "role": message.role,
            "content": message.content,
        }
        for message in payload.messages
        if message.role in {"user", "assistant"} and isinstance(message.content, str)
    ]

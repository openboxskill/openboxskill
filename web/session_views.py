"""Shared privacy-safe projections for task Session API responses."""

from __future__ import annotations

from typing import Any

from capabilities.task_permissions import load_task_permission_policy
from web.dependencies import AppServices


def project_effective_task_permissions(
    saved: dict[str, Any],
    services: AppServices,
) -> dict[str, Any]:
    """Expose the same fail-closed task policy that execution will enforce."""
    runtime = services.container.runtime
    roots = getattr(runtime, "permission_roots", None) or [
        services.settings.resolved_agent_workspace,
        *services.capability_manager.snapshot()["permissions"]["roots"],
    ]
    projected = dict(saved)
    metadata = dict(projected.get("metadata") or {})
    metadata["task_permissions"] = load_task_permission_policy(
        metadata.get("task_permissions"),
        roots,
    )
    projected["metadata"] = metadata
    return projected

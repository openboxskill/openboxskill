"""Task management and cross-host handoff messages for the mobile connector."""

from __future__ import annotations

import urllib.parse
from collections.abc import Callable
from typing import Any

from capabilities.org_approvals import OrgApprovalService
from mobile.connector.views import (
    sanitize_goal,
    sanitize_goal_events,
    sanitize_project_move_preview,
    sanitize_project_move_result,
    sanitize_task,
    sanitize_task_list,
)

JsonCall = Callable[[str, dict[str, Any]], dict[str, Any]]
JsonGet = Callable[[str], dict[str, Any]]


def _project_move_target(payload: dict[str, Any]) -> dict[str, Any]:
    """Build the path-free target accepted by the authoritative desktop API."""
    if payload.get("unbind") is True:
        return {"unbind": True}
    return {
        key: value
        for key, value in {
            "target_project_id": str(payload.get("target_project_id") or ""),
            "target_project_host_id": str(
                payload.get("target_project_host_id") or ""
            ),
            "target_portable_key": str(payload.get("target_portable_key") or ""),
            "unbind": False,
        }.items()
        if value != ""
    }


def invoke_task_message(
    payload: dict[str, Any],
    *,
    base_url: str,
    get_json: JsonGet,
    post_json: JsonCall,
    patch_json: JsonCall,
    put_json: JsonCall,
    delete_json: JsonCall,
) -> dict[str, Any] | None:
    message_type = payload.get("type")
    if message_type == "org_approval_list_request":
        result = get_json(f"{base_url}/api/org-approvals")
        items = [
            OrgApprovalService.mobile_projection(item)
            for item in result.get("items") or []
        ][:50]
        return {"type": "org_approval_list", "items": items, "count": len(items)}
    if message_type == "task_list_request":
        query: dict[str, Any] = {
            "limit": max(1, min(int(payload.get("limit") or 50), 100)),
            "include_archived": str(payload.get("include_archived") is True).lower(),
            "offset": max(0, int(payload.get("offset") or 0)),
        }
        if str(payload.get("search") or "").strip():
            query["query"] = str(payload["search"]).strip()[:200]
        return sanitize_task_list(
            get_json(f"{base_url}/api/history?{urllib.parse.urlencode(query)}")
        )
    if message_type == "task_handoff_import":
        result = post_json(
            f"{base_url}/api/session-handoffs/import",
            {"bundle": payload.get("bundle"), "confirmed": payload.get("confirmed") is True},
        )
        return {
            "type": "task_handoff_import",
            "created": bool(result.get("created")),
            "task": sanitize_task(result.get("task") or {}),
        }
    if message_type == "goal_handoff_import":
        result = post_json(
            f"{base_url}/api/goal-handoffs/import",
            {"bundle": payload.get("bundle"), "confirmed": payload.get("confirmed") is True},
        )
        return {
            "type": "goal_handoff_import",
            "session_created": bool(result.get("session_created")),
            "goal_created": bool(result.get("goal_created")),
            "task": sanitize_task(result.get("task") or {}),
            "goal": sanitize_goal(result.get("goal")),
        }
    thread_id = urllib.parse.quote(str(payload.get("thread_id") or ""), safe="")
    endpoint = f"{base_url}/api/sessions/{thread_id}"
    if message_type in {
        "task_project_move_preview",
        "task_project_move_execute",
    }:
        body = {
            "expected_updated_at": str(payload.get("expected_updated_at") or ""),
            **_project_move_target(payload),
        }
        if message_type == "task_project_move_preview":
            result = post_json(f"{endpoint}/project-move/preview", body)
            return sanitize_project_move_preview(result)
        body.update(
            {
                "move_id": str(payload.get("move_id") or ""),
                "semantic_restart_goal": payload.get("semantic_restart_goal") is True,
                "retarget_automations": payload.get("retarget_automations") is True,
                "remove_clean_worktrees": payload.get("remove_clean_worktrees") is True,
                "confirmed": payload.get("confirmed") is True,
            }
        )
        result = post_json(f"{endpoint}/project-move", body)
        return sanitize_project_move_result(result)
    if message_type == "goal_handoff_discard":
        result = delete_json(f"{endpoint}/goal-handoff?confirm=true", {})
        return {
            "type": "goal_handoff_discarded",
            "thread_id": result.get("thread_id"),
            "status": result.get("status"),
        }
    if message_type == "task_detail_request":
        return {"type": "task_detail", "task": sanitize_task(get_json(endpoint))}
    if message_type == "task_handoff_export":
        result = get_json(f"{endpoint}/handoff")
        return {"type": "task_handoff", "bundle": result.get("bundle")}
    goal_endpoint = f"{base_url}/api/threads/{thread_id}/goal"
    if message_type == "goal_detail_request":
        goal = get_json(goal_endpoint)
        events = get_json(f"{goal_endpoint}/events")
        return {
            "type": "goal_detail",
            "goal": sanitize_goal(goal),
            "events": sanitize_goal_events(events.get("events")),
        }
    if message_type == "goal_create":
        result = post_json(
            goal_endpoint,
            {
                "objective": str(payload.get("objective") or ""),
                "success_criteria": list(payload.get("success_criteria") or [])[:20],
                "constraints": list(payload.get("constraints") or [])[:20],
                "auto_continue": payload.get("auto_continue") is not False,
            },
        )
        return {"type": "goal_create", "goal": sanitize_goal(result)}
    if message_type == "goal_update":
        body = {
            key: payload[key]
            for key in ("action", "objective", "success_criteria", "constraints")
            if key in payload
        }
        return {
            "type": "goal_update",
            "goal": sanitize_goal(patch_json(goal_endpoint, body)),
        }
    if message_type == "goal_handoff_export":
        result = post_json(
            f"{goal_endpoint}/handoff",
            {"confirmed": payload.get("confirmed") is True},
        )
        return {
            "type": "goal_handoff",
            "bundle": result.get("bundle"),
            "source_goal": sanitize_goal(result.get("source_goal")),
        }
    if message_type not in {"task_update", "task_mode", "task_fork", "task_delete"}:
        return None
    if message_type == "task_update":
        result = patch_json(
            endpoint,
            {key: payload[key] for key in ("title", "pinned", "archived") if key in payload},
        )
    elif message_type == "task_mode":
        result = put_json(f"{endpoint}/mode", {"mode": str(payload.get("mode") or "")})
    elif message_type == "task_fork":
        result = post_json(
            f"{endpoint}/fork",
            {"thread_id": str(payload.get("new_thread_id") or "")},
        )
    else:
        delete_json(endpoint, {})
        return {
            "type": "task_delete",
            "thread_id": str(payload.get("thread_id")),
            "deleted": True,
        }
    return {"type": message_type, "task": sanitize_task(result)}

"""Path-free public projections for encrypted mobile connector responses."""

from __future__ import annotations

from typing import Any


def sanitize_project(item: dict[str, Any]) -> dict[str, Any]:
    result = dict(item)
    if result.get("project_id"):
        result.pop("path", None)
    return result


def sanitize_project_context(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        return {}
    allowed = {
        "project_name", "project_id", "project_host_id", "portable_key",
        "source_project_id", "source_project_host_id", "source_portable_key",
        "relative_path", "selected_files", "worktree_id",
    }
    return {key: value[key] for key in allowed if key in value}


def sanitize_task(session: dict[str, Any]) -> dict[str, Any]:
    metadata = session.get("metadata") if isinstance(session.get("metadata"), dict) else {}
    state = session.get("state") if isinstance(session.get("state"), dict) else {}
    messages = []
    for item in list(session.get("messages") or [])[-200:]:
        if not isinstance(item, dict) or item.get("role") not in {"user", "assistant"}:
            continue
        messages.append({
            key: item[key]
            for key in (
                "id", "role", "content", "withdrawn", "withdrawn_at", "quote",
                "queued_at", "automation_input",
            )
            if key in item
        })
    public_metadata = {
        key: metadata[key]
        for key in (
            "title", "pinned", "archived", "created_at", "archived_at",
            "parent_thread_id", "forked_at", "collaboration_mode",
            "collaboration_mode_source",
            "handoff_transfer_id", "handoff_source_host_id",
            "handoff_source_thread_id", "handoff_source_revision",
            "handoff_source_mode", "handoff_imported_at",
        )
        if key in metadata
    }
    return {
        "thread_id": str(session.get("thread_id") or ""),
        "messages": messages,
        "metadata": public_metadata,
        "project_context": sanitize_project_context(state.get("project_context")),
        "goal": session.get("goal") if isinstance(session.get("goal"), dict) else {},
        "updated_at": session.get("updated_at"),
    }


def sanitize_task_list(result: dict[str, Any]) -> dict[str, Any]:
    items = []
    for raw in list(result.get("items") or []):
        if not isinstance(raw, dict):
            continue
        item = {
            key: raw[key]
            for key in (
                "thread_id", "title", "user_input", "task_type", "agent",
                "message_count", "source", "pinned", "archived", "created_at",
                "archived_at", "parent_thread_id", "forked_at", "collaboration_mode",
                "collaboration_mode_source", "task_permissions_active", "updated_at",
                "goal",
            )
            if key in raw
        }
        item["project_context"] = sanitize_project_context(raw.get("project_context"))
        items.append(item)
    offset = int(result.get("offset") or 0)
    return {
        "type": "task_list", "items": items, "count": len(items), "offset": offset,
        "total": int(result.get("total") or len(items)),
        "next_offset": offset + len(items) if result.get("has_more") else None,
        "has_more": bool(result.get("has_more")),
    }


def sanitize_goal(value: Any) -> dict[str, Any]:
    """Expose Goal contracts and lifecycle without leases, run IDs, or raw evidence."""
    if not isinstance(value, dict):
        return {}
    allowed = {
        "goal_id", "thread_id", "objective", "success_criteria", "constraints",
        "status", "revision", "block_streak", "block_epoch",
        "created_at", "updated_at", "completed_at", "cleared_at", "auto_continue",
        "continuation_status", "continuation_round", "no_progress_streak",
        "handoff_transfer_id", "handoff_source_host_id", "handoff_source_goal_id",
        "handoff_source_revision", "handoff_source_status", "handoff_imported_at",
    }
    return {key: value[key] for key in allowed if key in value}


def sanitize_goal_events(value: Any) -> list[dict[str, Any]]:
    """Keep transition shape while dropping payloads that may contain evidence or run IDs."""
    result = []
    for event in list(value or [])[-100:]:
        if not isinstance(event, dict):
            continue
        result.append(
            {
                key: event[key]
                for key in (
                    "event_id", "goal_id", "thread_id", "event_type", "actor",
                    "from_status", "to_status", "created_at",
                )
                if key in event
            }
        )
    return result


def sanitize_project_move_preview(result: dict[str, Any]) -> dict[str, Any]:
    """Project a linked-object review without local paths or runtime internals."""
    goal = result.get("goal") if isinstance(result.get("goal"), dict) else None
    automations = result.get("automations")
    worktrees = result.get("worktrees")
    required = result.get("required_options")
    return {
        "type": "task_project_move_preview",
        "thread_id": str(result.get("thread_id") or ""),
        "expected_updated_at": result.get("expected_updated_at"),
        "target_project_id": result.get("target_project_id"),
        "goal": None if goal is None else {
            key: goal[key]
            for key in (
                "goal_id", "objective", "status", "can_semantic_restart",
            )
            if key in goal
        },
        "automations": [
            {
                key: item[key]
                for key in (
                    "automation_id", "name", "status", "can_retarget",
                )
                if key in item
            }
            for item in (automations if isinstance(automations, list) else [])
            if isinstance(item, dict)
        ],
        "worktrees": [
            {
                key: item[key]
                for key in (
                    "worktree_id", "branch", "status", "dirty",
                    "can_remove_preserving_branch",
                )
                if key in item
            }
            for item in (worktrees if isinstance(worktrees, list) else [])
            if isinstance(item, dict)
        ],
        "required_options": {
            key: bool(required.get(key))
            for key in (
                "semantic_restart_goal", "retarget_automations",
                "remove_clean_worktrees",
            )
        } if isinstance(required, dict) else {},
        "has_unsafe_blockers": bool(result.get("has_unsafe_blockers")),
    }


def sanitize_project_move_result(result: dict[str, Any]) -> dict[str, Any]:
    """Return the moved public task and linked-object counts, not store IDs."""
    linked = result.get("linked") if isinstance(result.get("linked"), dict) else {}
    finalized = linked.get("finalized_automations")
    removed = linked.get("removed_worktree_ids")
    return {
        "type": "task_project_move",
        "changed": bool(result.get("changed")),
        "task": sanitize_task(result.get("task") or {}),
        "linked": {
            "goal_semantic_restart": bool(linked.get("goal_semantic_restart")),
            "automations_retargeted": len(finalized) if isinstance(finalized, list) else 0,
            "worktrees_removed": len(removed) if isinstance(removed, list) else 0,
        },
    }


def sanitize_guidance_response(
    message_type: str, result: dict[str, Any]
) -> dict[str, Any]:
    value = dict(result)
    for key in ("path", "project_path", "profile_project_path", "target_path"):
        value.pop(key, None)
    if isinstance(value.get("project"), dict):
        value["project"] = sanitize_project(value["project"])
    if isinstance(value.get("rules"), list):
        rules = []
        for rule in value["rules"]:
            sanitized = dict(rule)
            filename = str(sanitized.pop("path", "")).replace("\\", "/").split("/")[-1]
            relative = sanitized.get("editable_relative_path")
            sanitized["display_path"] = (
                f"{relative}/{filename}" if relative not in {None, "."} else filename
            ) if sanitized.get("scope") == "project" else f"global/{filename}"
            rules.append(sanitized)
        value["rules"] = rules
    for collection in ("items", "events", "guidance_events"):
        if isinstance(value.get(collection), list):
            value[collection] = [
                {key: field for key, field in dict(item).items()
                 if key not in {"path", "project_path", "target_path"}}
                for item in value[collection]
            ]
    if isinstance(value.get("event"), dict):
        value["event"] = {
            key: field for key, field in value["event"].items()
            if key not in {"path", "project_path", "target_path"}
        }
    return {"type": message_type.removesuffix("_request"), **value}


_GUIDANCE_SYNC_IMPORT_KEYS = {
    "import_id",
    "source_host_id",
    "source_project_id",
    "portable_key",
    "relative_path",
    "base_sha256",
    "remote_sha256",
    "import_local_sha256",
    "merge_status",
    "status",
    "result_code",
    "created_at",
    "updated_at",
}
_GUIDANCE_SYNC_RECEIPT_KEYS = {
    "receipt_id",
    "import_id",
    "direction",
    "source_host_id",
    "source_project_id",
    "portable_key",
    "local_host_id",
    "local_portable_key",
    "relative_path",
    "result_code",
    "created_at",
}
_GUIDANCE_SYNC_SCALAR_KEYS = {
    "import_id",
    "merge_status",
    "status",
    "result_code",
    "changed",
    "before_sha256",
    "after_sha256",
    "count",
}


def _sanitize_guidance_sync_import(
    record: dict[str, Any], *, include_content: bool
) -> dict[str, Any]:
    projected = {
        key: record[key] for key in _GUIDANCE_SYNC_IMPORT_KEYS if key in record
    }
    if include_content and isinstance(record.get("content"), str):
        projected["content"] = record["content"]
    return projected


def sanitize_guidance_sync_response(
    message_type: str, result: dict[str, Any]
) -> dict[str, Any]:
    """Whitelist portable identities, relative paths, and merge status only."""
    value: dict[str, Any] = {
        key: result[key] for key in _GUIDANCE_SYNC_SCALAR_KEYS if key in result
    }
    if isinstance(result.get("items"), list):
        value["items"] = [
            (
                _sanitize_guidance_sync_import(item, include_content=False)
                if "merge_status" in item
                else {
                    key: item[key]
                    for key in _GUIDANCE_SYNC_RECEIPT_KEYS
                    if key in item
                }
            )
            for item in result["items"]
            if isinstance(item, dict)
        ]
    if isinstance(result.get("import"), dict):
        value["import"] = _sanitize_guidance_sync_import(
            result["import"], include_content=True
        )
    if isinstance(result.get("receipt"), dict):
        value["receipt"] = {
            key: result["receipt"][key]
            for key in _GUIDANCE_SYNC_RECEIPT_KEYS
            if key in result["receipt"]
        }
    return {"type": message_type.removesuffix("_request"), **value}

"""Build paged task-history views from compact Session summaries."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any


def build_session_history_page(
    *,
    memory_records: list[dict[str, Any]],
    session_summaries: list[dict[str, Any]],
    deleted_thread_ids: set[str],
    known_thread_ids: set[str],
    goal_for_thread: Callable[[str], dict[str, Any] | None],
    permission_projector: Callable[[dict[str, Any]], dict[str, Any]],
    limit: int,
    offset: int,
    archived_only: bool,
    query: str,
) -> dict[str, Any]:
    """Merge authoritative task summaries with legacy memory-only history rows."""
    latest_by_thread: dict[str, dict[str, Any]] = {}
    unthreaded: list[dict[str, Any]] = []
    for record in reversed(memory_records):
        thread_id = record.get("thread_id")
        if isinstance(thread_id, str) and thread_id:
            latest_by_thread.setdefault(thread_id, record)
        elif not archived_only:
            unthreaded.append(record)

    items: list[dict[str, Any]] = []
    for summary in session_summaries:
        thread_id = str(summary["thread_id"])
        item = dict(latest_by_thread.pop(thread_id, {}))
        projected = permission_projector(summary)
        state = projected.get("state") or {}
        metadata = projected.get("metadata") or {}
        task_permissions = metadata.get("task_permissions") or {}
        task_permissions_active = any(
            task_permissions.get(key)
            for key in (
                "roots",
                "denied_paths",
                "read_only_paths",
                "allowed_commands",
                "denied_commands",
            )
        ) or task_permissions.get("rules_status") == "invalid_blocked"
        latest_user = str(summary.get("latest_user") or "未命名任务")
        item.update(
            {
                "thread_id": thread_id,
                "user_input": latest_user,
                "task_type": item.get("task_type") or state.get("task_type"),
                "agent": item.get("agent") or state.get("agent"),
                "project_context": state.get("project_context") or {},
                "message_count": int(summary.get("message_count") or 0),
                "source": "mobile" if thread_id.startswith("remote-mobile") else "desktop",
                "title": metadata.get("title") or latest_user,
                "pinned": bool(metadata.get("pinned")),
                "archived": bool(metadata.get("archived")),
                "sidebar_order": metadata.get("sidebar_order"),
                "created_at": metadata.get("created_at"),
                "archived_at": metadata.get("archived_at"),
                "parent_thread_id": metadata.get("parent_thread_id"),
                "forked_at": metadata.get("forked_at"),
                "collaboration_mode": metadata.get("collaboration_mode", "build"),
                "collaboration_mode_source": metadata.get(
                    "collaboration_mode_source", "system"
                ),
                "task_permissions_active": bool(task_permissions_active),
                "task_permissions_revision": task_permissions.get("revision"),
                "updated_at": summary.get("updated_at") or item.get("timestamp"),
                "goal": goal_for_thread(thread_id) or {},
            }
        )
        items.append(item)

    if not archived_only:
        for thread_id, summary in latest_by_thread.items():
            if thread_id in known_thread_ids or thread_id in deleted_thread_ids:
                continue
            items.append(
                {
                    **summary,
                    "title": summary.get("user_input"),
                    "pinned": False,
                    "archived": False,
                    "updated_at": summary.get("timestamp"),
                }
            )
        items.extend(
            {
                **summary,
                "title": summary.get("user_input"),
                "pinned": False,
                "archived": False,
                "updated_at": summary.get("timestamp"),
            }
            for summary in unthreaded
        )

    items.sort(
        key=lambda item: (
            str(item.get("updated_at") or item.get("timestamp") or ""),
            str(item.get("thread_id") or ""),
        ),
        reverse=True,
    )
    items.sort(
        key=lambda item: (
            not bool(item.get("pinned")),
            0 if item.get("sidebar_order") is None else 1,
            item.get("sidebar_order") or 0,
        )
    )
    terms = [term for term in query.casefold().split() if term]
    if terms:
        items = [
            item
            for item in items
            if all(
                term
                in " ".join(
                    str(value)
                    for value in (
                        item.get("thread_id"),
                        item.get("title"),
                        item.get("user_input"),
                        item.get("agent"),
                        item.get("task_type"),
                        (item.get("project_context") or {}).get("project_name"),
                        (item.get("project_context") or {}).get("project_path"),
                    )
                    if value
                ).casefold()
                for term in terms
            )
        ]
    total = len(items)
    visible = items[offset : offset + limit]
    return {
        "items": visible,
        "count": len(visible),
        "total": total,
        "limit": limit,
        "offset": offset,
        "has_more": offset + len(visible) < total,
        "query": query,
    }

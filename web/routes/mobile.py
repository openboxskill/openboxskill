"""Mobile connector, history, and durable knowledge routes."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request, Response

from core.session_lifecycle import (
    SessionDeleteBusy,
    SessionDeleteLinkedAutomations,
    SessionDeleteLinkedWorktrees,
    SessionDeleteNotArchived,
    SessionDeleteNotFound,
    SessionDeleteRecoverable,
    delete_session_permanently,
)
from web.dependencies import AppServices
from web.schemas import (
    CollaborationModeRequest,
    KnowledgeNoteRequest,
    MobileProjectTreeRequest,
    SessionMetadataRequest,
)
from web.session_views import project_effective_task_permissions


def create_mobile_router(services: AppServices) -> APIRouter:
    router = APIRouter()
    project_catalog = services.project_catalog

    @router.post("/api/knowledge-notes", status_code=201)
    def save_knowledge_note(
        payload: KnowledgeNoteRequest,
        request: Request,
    ) -> dict[str, Any]:
        """Persist first locally, then enqueue the same note for semantic mining."""
        timestamp = datetime.now(UTC)
        title = (payload.title or "手机记录").strip() or "手机记录"
        safe_title = (
            "".join(
                character if character.isalnum() or character in {"-", "_"} else "-"
                for character in title
            ).strip("-")[:60]
            or "note"
        )
        filename = f"{timestamp.strftime('%Y%m%dT%H%M%S%fZ')}-{uuid4().hex[:8]}-{safe_title}.md"
        content = (
            f"# {title}\n\n"
            f"- 来源：{payload.source}\n"
            f"- 记录时间：{timestamp.isoformat()}\n\n"
            f"{payload.content.strip()}\n"
        )
        runtime = request.app.state.container.runtime
        path = runtime.memory.add_knowledge(filename, content)
        runtime.memory.add_conversation(
            user_input=f"[知识归档]\n{payload.content.strip()}",
            task_type="knowledge_archive",
            agent="knowledge_agent",
            result={
                "status": "success",
                "result": f"知识已归档：{filename}",
                "knowledge_file": filename,
            },
            thread_id="remote-mobile-knowledge",
        )
        return {
            "status": "saved",
            "name": path.name,
            "saved_at": timestamp.isoformat(),
        }

    @router.post("/api/mobile-history")
    def mobile_history(request: Request) -> dict[str, Any]:
        """Return the bounded authoritative phone thread to the local connector."""
        session = request.app.state.container.runtime.context_engine.sessions.load("remote-mobile")
        messages = []
        for item in session.get("messages", [])[-100:]:
            if item.get("role") not in {"user", "assistant"}:
                continue
            if not str(item.get("content", "")).strip() and not item.get("withdrawn"):
                continue
            entry: dict[str, Any] = {
                "id": str(item.get("id") or uuid4()),
                "role": str(item.get("role")),
                "content": "" if item.get("withdrawn") else str(item.get("content", "")),
            }
            entry.update(
                {
                    key: item[key]
                    for key in ("withdrawn", "withdrawn_at", "quote", "queued_at")
                    if key in item
                }
            )
            messages.append(entry)
        return {
            "type": "history",
            "messages": messages,
            "updated_at": session.get("updated_at"),
        }

    @router.post("/api/messages/{message_id}/withdraw")
    def withdraw_message(message_id: str, request: Request) -> dict[str, Any]:
        """Mark a message as withdrawn without deleting it."""
        sessions = request.app.state.container.runtime.context_engine.sessions
        thread_id = "remote-mobile"
        session = sessions.load(thread_id)
        messages = session.get("messages", [])
        found = False
        for msg in messages:
            if msg.get("id") == message_id:
                msg["withdrawn"] = True
                msg["withdrawn_at"] = datetime.now(UTC).isoformat()
                found = True
                break
        if not found:
            raise HTTPException(status_code=404, detail="Message not found")
        sessions.save(thread_id, messages, session.get("state"))
        return {"status": "withdrawn", "message_id": message_id}

    @router.post("/api/mobile-projects")
    def mobile_projects() -> dict[str, Any]:
        """Return the authorized project catalog through the encrypted connector."""
        items = project_catalog.projects()
        return {
            "type": "projects",
            "items": items,
            "count": len(items),
        }

    @router.post("/api/mobile-project-tree")
    def mobile_project_tree(payload: MobileProjectTreeRequest) -> dict[str, Any]:
        try:
            result = project_catalog.tree(
                payload.project_path,
                payload.relative_path,
                project_id=payload.project_id,
                project_host_id=payload.project_host_id,
                portable_key=payload.portable_key,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"type": "project_tree", **result}

    @router.get("/api/sessions/{thread_id}")
    def session(thread_id: str, request: Request) -> dict[str, Any]:
        """Restore one complete persisted Context Engine thread."""
        sessions = request.app.state.container.runtime.context_engine.sessions
        saved = project_effective_task_permissions(sessions.load(thread_id), services)
        if saved.get("metadata", {}).get("deleted"):
            raise HTTPException(status_code=410, detail="Session was permanently deleted")
        return {
            **saved,
            "goal": request.app.state.container.runtime.goal_store.current(thread_id) or {},
        }

    @router.patch("/api/sessions/{thread_id}")
    async def update_session(
        thread_id: str,
        payload: SessionMetadataRequest,
        request: Request,
    ) -> dict[str, Any]:
        """Rename, pin, archive, or restore one local task."""
        changes = payload.model_dump(exclude_unset=True)
        if not changes:
            raise HTTPException(status_code=422, detail="At least one metadata field is required")
        sessions = request.app.state.container.runtime.context_engine.sessions
        try:
            if "archived" in changes:
                updated = services.message_queue.mutate_if_idle(
                    thread_id,
                    lambda: sessions.update_metadata(thread_id, **changes),
                )
                if updated is None:
                    raise HTTPException(
                        status_code=409,
                        detail="Active or queued sessions cannot change archive state",
                    )
            else:
                updated = sessions.update_metadata(thread_id, **changes)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if updated is None:
            raise HTTPException(status_code=404, detail="Session not found")
        if changes.get("archived") is True:
            project_context = updated.get("state", {}).get("project_context") or {}
            hook_cwd = Path(
                project_context.get("project_path")
                or request.state.runtime.permission_workspace
            ).resolve()
            await request.state.runtime.hook_manager.finish_session(
                thread_id,
                cwd=hook_cwd,
                reason="archived",
            )
        return updated

    @router.put("/api/sessions/{thread_id}/mode")
    async def update_collaboration_mode(
        thread_id: str,
        payload: CollaborationModeRequest,
        request: Request,
    ) -> dict[str, Any]:
        """Persist Plan/Build mode only while the task is idle."""
        runtime = request.app.state.container.runtime
        if await runtime.checkpoints.conversation_has_open_run(thread_id):
            raise HTTPException(
                status_code=409,
                detail="Active or queued sessions cannot change collaboration mode",
            )
        sessions = runtime.context_engine.sessions
        try:
            updated = services.message_queue.mutate_if_idle(
                thread_id,
                lambda: sessions.set_collaboration_mode(thread_id, payload.mode),
            )
        except ValueError as exc:
            raise HTTPException(status_code=410, detail=str(exc)) from exc
        if updated is None:
            raise HTTPException(
                status_code=409,
                detail="Active or queued sessions cannot change collaboration mode",
            )
        return updated

    @router.delete("/api/sessions/{thread_id}", status_code=204)
    async def delete_session(thread_id: str, request: Request) -> Response:
        """Erase an archived idle Session while retaining a content-free tombstone."""
        try:
            await delete_session_permanently(
                container=request.app.state.container,
                message_queue=services.message_queue,
                thread_id=thread_id,
                runtime=request.state.runtime,
            )
        except SessionDeleteNotFound as exc:
            raise HTTPException(status_code=404, detail="Session not found") from exc
        except SessionDeleteNotArchived as exc:
            raise HTTPException(
                status_code=409,
                detail="Session must be archived before deletion",
            ) from exc
        except SessionDeleteBusy as exc:
            raise HTTPException(status_code=409, detail="Active sessions cannot be deleted") from exc
        except SessionDeleteRecoverable as exc:
            raise HTTPException(
                status_code=409,
                detail="Recoverable sessions cannot be deleted",
            ) from exc
        except SessionDeleteLinkedAutomations as exc:
            raise HTTPException(
                status_code=409,
                detail="Delete or retarget linked automations first",
            ) from exc
        except SessionDeleteLinkedWorktrees as exc:
            raise HTTPException(
                status_code=409,
                detail="Remove linked worktrees first",
            ) from exc
        return Response(status_code=204)

    return router

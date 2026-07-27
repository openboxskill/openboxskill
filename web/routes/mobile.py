"""Mobile connector, history, and durable knowledge routes."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Query, Request, Response

from web.dependencies import AppServices
from web.schemas import KnowledgeNoteRequest, MobileProjectTreeRequest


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
        messages = [
            {
                "id": str(item.get("id") or uuid4()),
                "role": str(item.get("role")),
                "content": str(item.get("content", "")),
            }
            for item in session.get("messages", [])[-100:]
            if item.get("role") in {"user", "assistant"} and str(item.get("content", "")).strip()
        ]
        return {
            "type": "history",
            "messages": messages,
            "updated_at": session.get("updated_at"),
        }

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
            result = project_catalog.tree(payload.project_path, payload.relative_path)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"type": "project_tree", **result}

    @router.get("/api/history")
    def history(
        request: Request,
        limit: int = Query(default=20, ge=1, le=100),
    ) -> dict[str, Any]:
        records = request.app.state.container.runtime.memory.get_conversations(1000)
        latest_by_thread: dict[str, dict[str, Any]] = {}
        unthreaded: list[dict[str, Any]] = []
        for record in reversed(records):
            thread_id = record.get("thread_id")
            if isinstance(thread_id, str) and thread_id:
                latest_by_thread.setdefault(thread_id, record)
            else:
                unthreaded.append(record)
        summaries = [*latest_by_thread.values(), *unthreaded]
        summaries.sort(
            key=lambda item: str(item.get("timestamp") or ""),
            reverse=True,
        )
        items = []
        sessions = request.app.state.container.runtime.context_engine.sessions
        for summary in summaries[:limit]:
            item = dict(summary)
            thread_id = item.get("thread_id")
            if isinstance(thread_id, str) and thread_id:
                saved_session = sessions.load(thread_id)
                state = saved_session.get("state") or {}
                item["project_context"] = state.get("project_context") or {}
                item["message_count"] = len(saved_session.get("messages") or [])
                item["source"] = "mobile" if thread_id.startswith("remote-mobile") else "desktop"
            items.append(item)
        return {"items": items, "count": len(items)}

    @router.get("/api/sessions/{thread_id}")
    def session(thread_id: str, request: Request) -> dict[str, Any]:
        """Restore one complete persisted Context Engine thread."""
        return request.app.state.container.runtime.context_engine.sessions.load(thread_id)

    @router.delete("/api/sessions/{thread_id}", status_code=204)
    def delete_session(thread_id: str, request: Request) -> Response:
        """Delete authoritative messages and the derived summary together."""
        sessions = request.app.state.container.runtime.context_engine.sessions
        if not sessions.delete(thread_id):
            raise HTTPException(status_code=404, detail="Session not found")
        return Response(status_code=204)

    return router

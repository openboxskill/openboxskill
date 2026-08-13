"""Persistent message actions shared by desktop and connector clients."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Request

from web.dependencies import AppServices


def create_message_actions_router(services: AppServices) -> APIRouter:
    del services
    router = APIRouter()

    def withdraw(thread_id: str, message_id: str, request: Request) -> dict[str, Any]:
        sessions = request.app.state.container.runtime.context_engine.sessions
        session = sessions.load(thread_id)
        messages = session.get("messages", [])
        for message in messages:
            if message.get("id") != message_id:
                continue
            if message.get("withdrawn"):
                raise HTTPException(status_code=409, detail="Message already withdrawn")
            message["withdrawn"] = True
            message["withdrawn_at"] = datetime.now(UTC).isoformat()
            sessions.save(thread_id, messages, session.get("state"))
            return {"status": "withdrawn", "message_id": message_id}
        raise HTTPException(status_code=404, detail="Message not found")

    @router.post("/api/threads/{thread_id}/messages/{message_id}/withdraw")
    def withdraw_message(
        thread_id: str,
        message_id: str,
        request: Request,
    ) -> dict[str, Any]:
        return withdraw(thread_id, message_id, request)

    @router.post("/api/withdraw")
    def withdraw_message_by_body(
        payload: dict[str, str],
        request: Request,
    ) -> dict[str, bool]:
        thread_id = payload.get("session_id", "").strip()
        message_id = payload.get("message_id", "").strip()
        if not thread_id or not message_id:
            raise HTTPException(
                status_code=422,
                detail="session_id and message_id are required",
            )
        withdraw(thread_id, message_id, request)
        return {"ok": True}

    return router

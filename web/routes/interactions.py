"""Read-only Browser/Computer Use evidence routes."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request

from web.dependencies import AppServices


def create_interactions_router(services: AppServices) -> APIRouter:
    del services
    router = APIRouter()

    def store(request: Request):
        return request.app.state.container.runtime.interaction_evidence

    @router.get("/api/runs/{run_id}/interactions")
    def list_interactions(run_id: str, request: Request) -> dict[str, Any]:
        items = store(request).list(run_id=run_id)
        return {"items": items, "count": len(items)}

    @router.get("/api/interactions/{evidence_id}")
    def get_interaction(evidence_id: str, request: Request) -> dict[str, Any]:
        try:
            return store(request).get(evidence_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Interaction evidence not found") from exc

    return router

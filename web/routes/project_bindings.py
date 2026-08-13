"""Explicit cross-host project identity binding routes."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query

from web.dependencies import AppServices
from web.schemas import (
    ProjectIdentityBindingDeleteRequest,
    ProjectIdentityBindingRequest,
)


def create_project_bindings_router(services: AppServices) -> APIRouter:
    router = APIRouter()
    catalog = services.project_catalog
    identities = catalog.identity_store

    @router.get("/api/projects/binding-candidates")
    def binding_candidates(
        portable_key: str = Query(pattern="^git_[0-9a-f]{64}$"),
    ) -> dict[str, Any]:
        """List every local candidate; never silently select an ambiguous checkout."""
        if identities is None:
            raise HTTPException(status_code=503, detail="Project identities are unavailable")
        items = [
            {
                key: item[key]
                for key in (
                    "name",
                    "kind",
                    "current",
                    "project_id",
                    "project_host_id",
                    "portable_key",
                )
            }
            for item in catalog.projects()
            if item.get("portable_key") == portable_key
        ]
        return {
            "type": "project_binding_candidates",
            "project_host_id": identities.host_id(),
            "portable_key": portable_key,
            "items": items,
            "count": len(items),
            "requires_selection": len(items) != 1,
        }

    @router.post("/api/projects/bindings", status_code=201)
    def create_binding(payload: ProjectIdentityBindingRequest) -> dict[str, Any]:
        """Persist only the exact user-confirmed foreign-to-local mapping."""
        if identities is None:
            raise HTTPException(status_code=503, detail="Project identities are unavailable")
        try:
            catalog.resolve_project(
                project_id=payload.local_project_id,
                portable_key=payload.portable_key,
            )
            binding = identities.bind_external(
                source_host_id=payload.source_host_id,
                source_project_id=payload.source_project_id,
                portable_key=payload.portable_key,
                local_project_id=payload.local_project_id,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {
            "type": "project_binding",
            "project_host_id": identities.host_id(),
            "binding": binding,
        }

    @router.get("/api/projects/bindings")
    def project_bindings() -> dict[str, Any]:
        """Return content-free mappings and their local audit history."""
        if identities is None:
            raise HTTPException(status_code=503, detail="Project identities are unavailable")
        items = identities.bindings()
        return {
            "type": "project_bindings",
            "project_host_id": identities.host_id(),
            "items": items,
            "count": len(items),
            "events": identities.binding_events(),
        }

    @router.delete("/api/projects/bindings")
    def delete_project_binding(
        payload: ProjectIdentityBindingDeleteRequest,
    ) -> dict[str, Any]:
        """Remove one exact mapping only after explicit confirmation."""
        if identities is None:
            raise HTTPException(status_code=503, detail="Project identities are unavailable")
        event = identities.delete_binding(
            payload.source_host_id, payload.source_project_id
        )
        if event is None:
            raise HTTPException(status_code=404, detail="Project binding not found")
        return {"deleted": True, "event": event}

    return router

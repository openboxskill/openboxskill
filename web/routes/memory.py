"""Explicit local memory and curated-knowledge management routes."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request, Response

from memory.memory import MemoryRestoreError
from memory.profile_store import ProfileConflictError, ProfileValidationError
from web.dependencies import AppServices
from web.schemas import MemoryStatusRequest, ProfileFieldRequest


def create_memory_router(_services: AppServices) -> APIRouter:
    router = APIRouter()

    @router.get("/api/memories")
    def list_memories(
        request: Request,
        limit: int = Query(default=50, ge=1, le=200),
        offset: int = Query(default=0, ge=0),
        status: str = Query(default="active"),
        project_id: str | None = Query(default=None, max_length=100),
        query: str = Query(default="", max_length=500),
    ) -> dict[str, Any]:
        try:
            return request.app.state.container.runtime.memory.list_memories(
                limit=limit,
                offset=offset,
                status=status,
                project_id=project_id,
                query=query,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.get("/api/user-profile")
    def get_user_profile(request: Request) -> dict[str, Any]:
        memory = request.app.state.container.runtime.memory
        snapshot = memory.profile_snapshot()
        fields = [
            {
                "name": name,
                "value": value,
                "value_type": _value_type(value),
            }
            for name, value in sorted(snapshot.values.items())
        ]
        return {
            **snapshot.to_dict(),
            "fields": fields,
            "events": [
                event
                for event in memory.profile_store.events(100)
                if event.get("phase") in {"committed", "recovered_commit"}
            ][:50],
        }

    @router.put("/api/user-profile/fields/{field}")
    def update_profile_field(
        field: str,
        payload: ProfileFieldRequest,
        request: Request,
    ) -> dict[str, Any]:
        try:
            snapshot = request.app.state.container.runtime.memory.profile_store.update_field(
                field,
                payload.value,
                expected_revision=payload.expected_revision,
            )
        except ProfileConflictError as exc:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "profile_revision_conflict",
                    "message": "用户画像已被其他操作更新，请刷新后重试。",
                    "expected_revision": exc.expected,
                    "actual_revision": exc.actual,
                },
            ) from exc
        except ProfileValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return snapshot.to_dict()

    @router.delete("/api/user-profile/fields/{field}")
    def delete_profile_field(
        field: str,
        request: Request,
        expected_revision: int = Query(ge=0),
        confirm: bool = Query(default=False),
    ) -> dict[str, Any]:
        if not confirm:
            raise HTTPException(status_code=409, detail="Explicit confirmation is required")
        try:
            snapshot = request.app.state.container.runtime.memory.profile_store.delete_field(
                field,
                expected_revision=expected_revision,
            )
        except ProfileConflictError as exc:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "profile_revision_conflict",
                    "message": "用户画像已被其他操作更新，请刷新后重试。",
                    "expected_revision": exc.expected,
                    "actual_revision": exc.actual,
                },
            ) from exc
        except ProfileValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return snapshot.to_dict()

    @router.get("/api/memories/{memory_id}")
    def get_memory(memory_id: str, request: Request) -> dict[str, Any]:
        try:
            return request.app.state.container.runtime.memory.get_memory(memory_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Memory not found") from exc

    @router.post("/api/memories/{memory_id}/forget")
    def forget_memory(
        memory_id: str,
        payload: MemoryStatusRequest,
        request: Request,
    ) -> dict[str, Any]:
        try:
            return request.app.state.container.runtime.memory.set_memory_status(
                memory_id,
                status="forgotten",
                reason=payload.reason,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Memory not found") from exc

    @router.post("/api/memories/{memory_id}/restore")
    def restore_memory(memory_id: str, request: Request) -> dict[str, Any]:
        try:
            return request.app.state.container.runtime.memory.set_memory_status(
                memory_id,
                status="active",
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Memory not found") from exc
        except MemoryRestoreError as exc:
            raise HTTPException(
                status_code=409,
                detail={"code": exc.code, "message": str(exc)},
            ) from exc

    @router.get("/api/knowledge")
    def list_knowledge(
        request: Request,
        limit: int = Query(default=100, ge=1, le=200),
        query: str = Query(default="", max_length=500),
    ) -> dict[str, Any]:
        return request.app.state.container.runtime.memory.list_knowledge(
            limit=limit,
            query=query,
        )

    @router.delete("/api/knowledge/{name}")
    def delete_knowledge(
        name: str,
        request: Request,
        confirm: bool = Query(default=False),
    ) -> Response:
        if not confirm:
            raise HTTPException(status_code=409, detail="Explicit confirmation is required")
        try:
            removed = request.app.state.container.runtime.memory.delete_knowledge(name)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if not removed:
            raise HTTPException(status_code=404, detail="Knowledge note not found")
        return Response(status_code=204)

    return router


def _value_type(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, (int, float)):
        return "number"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return "string"

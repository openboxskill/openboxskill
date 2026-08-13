"""Read-only child-agent lifecycle and message evidence routes."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request

from core.goal_handoff import GoalHandoffError
from core.goal_handoff_lifecycle import GoalHandoffBusy, export_goal_handoff, import_goal_handoff
from core.goals import GoalTransitionError
from core.session_handoff import destination_thread_id
from core.subagent_handoff import (
    SubagentHandoffError,
    build_subagent_handoff_bundle,
    verify_subagent_handoff_bundle,
)
from web.dependencies import AppServices
from web.schemas import (
    SubagentActionRequest,
    SubagentHandoffImportRequest,
    SubagentMessageRequest,
    SubagentPeerMessageRequest,
    SubagentSpawnRequest,
)


def create_subagents_router(services: AppServices) -> APIRouter:
    router = APIRouter()

    def public(item: dict[str, Any]) -> dict[str, Any]:
        checkpoint = item.get("checkpoint") or {}
        return {
            key: item.get(key)
            for key in (
                "subagent_id", "logical_id", "thread_id", "parent_run_id", "agent",
                "task_type", "request", "status", "result", "verification",
                "spawned_by", "spawn_kind", "created_at", "started_at", "finished_at",
                "updated_at", "checkpoint_revision",
            )
        } | {"checkpoint_phase": checkpoint.get("phase")}

    def store(request: Request):
        return request.app.state.container.runtime.subagent_store

    def execution_runtime(item: dict[str, Any], request: Request):
        return (
            services.run_registry.runtime_for(item["parent_run_id"])
            or request.app.state.container.runtime
        )

    @router.get("/api/threads/{thread_id}/subagents")
    def list_subagents(thread_id: str, request: Request) -> dict[str, Any]:
        items = [public(item) for item in store(request).list(thread_id=thread_id)]
        return {"items": items, "count": len(items)}

    @router.get("/api/threads/{thread_id}/subagent-dag")
    def get_subagent_dag(thread_id: str, request: Request) -> dict[str, Any]:
        return store(request).dag_view(thread_id)

    @router.get("/api/threads/{thread_id}/subagent-timeline")
    def get_subagent_timeline(
        thread_id: str,
        request: Request,
        view: str = Query(default="full"),
    ) -> dict[str, Any]:
        child_store = store(request)
        if view == "mobile":
            items = child_store.timeline_mobile(thread_id)
        else:
            items = child_store.timeline(thread_id)
        return {"items": items, "count": len(items)}

    @router.get("/api/threads/{thread_id}/subagent-handoff")
    async def export_subagent_handoff(
        thread_id: str,
        request: Request,
        confirmed: bool = Query(default=False),
    ) -> dict[str, Any]:
        if not confirmed:
            raise HTTPException(
                status_code=409,
                detail="Explicit confirmation is required because the source Goal will pause",
            )
        try:
            result = await export_goal_handoff(
                container=request.app.state.container,
                message_queue=services.message_queue,
                project_catalog=services.project_catalog,
                source_thread_id=thread_id,
                runtime=request.state.runtime,
            )
        except GoalHandoffBusy as exc:
            raise HTTPException(status_code=409, detail="Active Goals cannot be handed off") from exc
        except GoalTransitionError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except (GoalHandoffError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if result is None:
            raise HTTPException(status_code=404, detail="Unfinished Goal or Session not found")
        goal_bundle, source_goal = result
        bundle = build_subagent_handoff_bundle(
            goal_bundle=goal_bundle,
            dag_tasks=store(request).list_tasks(thread_id),
        )
        return {
            "type": "subagent_handoff",
            "bundle": bundle,
            "source_goal": source_goal,
        }

    @router.post("/api/subagent-handoffs/import")
    async def import_subagent_handoff(
        payload: SubagentHandoffImportRequest,
        request: Request,
    ) -> dict[str, Any]:
        if not payload.confirmed:
            raise HTTPException(status_code=409, detail="Explicit import confirmation is required")
        try:
            verified = verify_subagent_handoff_bundle(payload.bundle)
        except SubagentHandoffError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        try:
            _session, goal, session_created, goal_created = await import_goal_handoff(
                container=request.app.state.container,
                message_queue=services.message_queue,
                project_catalog=services.project_catalog,
                bundle=verified["goal_bundle"],
                runtime=request.state.runtime,
            )
        except GoalHandoffBusy as exc:
            raise HTTPException(status_code=409, detail="Goal handoff destination is active") from exc
        except (GoalTransitionError, FileExistsError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except GoalHandoffError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except ValueError as exc:
            status = 409 if "explicit local binding" in str(exc) else 422
            raise HTTPException(status_code=status, detail=str(exc)) from exc
        outcome = store(request).import_handoff_tasks(
            thread_id=destination_thread_id(verified["goal_bundle"]["session_bundle"]),
            parent_run_id=f"handoff:{verified['transfer_id'][:60]}",
            nodes=verified["subagent_dag"]["nodes"],
        )
        return {
            "type": "subagent_handoff_import",
            "session_created": session_created,
            "goal_created": goal_created,
            "goal": goal,
            "dag": outcome,
        }

    @router.post("/api/threads/{thread_id}/subagent-handoff/resume")
    def resume_subagent_handoff(
        thread_id: str,
        request: Request,
        confirm: bool = Query(default=False),
    ) -> dict[str, Any]:
        if not confirm:
            raise HTTPException(
                status_code=409,
                detail="Explicit confirmation is required before imported tasks resume",
            )
        child_store = store(request)
        resumed = child_store.resume_imported_tasks(thread_id)
        return {
            "type": "subagent_handoff_resumed",
            "thread_id": thread_id,
            "resumed": resumed,
            "dag": child_store.dag_view(thread_id),
        }

    @router.get("/api/subagents/{subagent_id}")
    def get_subagent(subagent_id: str, request: Request) -> dict[str, Any]:
        try:
            return public(store(request).get(subagent_id))
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Subagent not found") from exc

    @router.get("/api/subagents/{subagent_id}/messages")
    def get_subagent_messages(
        subagent_id: str,
        request: Request,
    ) -> dict[str, Any]:
        try:
            store(request).get(subagent_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Subagent not found") from exc
        items = store(request).messages(subagent_id)
        return {"items": items, "count": len(items)}

    @router.post("/api/subagents/{subagent_id}/messages", status_code=201)
    def send_subagent_message(
        subagent_id: str,
        payload: SubagentMessageRequest,
        request: Request,
    ) -> dict[str, Any]:
        try:
            return store(request).add_instruction(subagent_id, payload.text)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Subagent not found") from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.post("/api/subagents/{subagent_id}/spawn", status_code=201)
    def spawn_subagent(
        subagent_id: str,
        payload: SubagentSpawnRequest,
        request: Request,
    ) -> dict[str, Any]:
        child_store = store(request)
        try:
            source = child_store.get(subagent_id)
            runtime = execution_runtime(source, request)
            if services.run_registry.runtime_for(source["parent_run_id"]) is None:
                raise RuntimeError("Parent run is not active")
            child = child_store.spawn_dynamic(
                thread_id=source["thread_id"],
                parent_run_id=source["parent_run_id"],
                sender_subagent_id=None,
                agent=payload.agent,
                task_type=payload.task_type,
                request=payload.request,
                authority=source["authority"],
                max_per_run=runtime.subagent_max_per_run,
            )
            return public(child)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Subagent not found") from exc
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.post("/api/subagents/{subagent_id}/peer-messages", status_code=201)
    def send_peer_message(
        subagent_id: str,
        payload: SubagentPeerMessageRequest,
        request: Request,
    ) -> dict[str, Any]:
        try:
            return store(request).send_peer_message(
                subagent_id,
                payload.recipient_subagent_id,
                payload.text,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Subagent not found") from exc
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.patch("/api/subagents/{subagent_id}")
    def control_subagent(
        subagent_id: str,
        payload: SubagentActionRequest,
        request: Request,
    ) -> dict[str, Any]:
        child_store = store(request)
        try:
            item = child_store.get(subagent_id)
            runtime = execution_runtime(item, request)
            if payload.action == "pause":
                if not runtime.subagent_controls.pause(subagent_id):
                    raise RuntimeError("Subagent is not running in this process")
                updated = child_store.request_pause(subagent_id)
            elif payload.action == "resume":
                updated = child_store.resume(subagent_id)
                runtime.subagent_controls.resume(subagent_id)
            else:
                updated = child_store.request_cancel(subagent_id)
                runtime.subagent_controls.cancel(subagent_id)
                runtime.approval_broker.cancel_run(
                    f"{item['parent_run_id']}:subagent:{subagent_id}"
                )
            return public(updated)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Subagent not found") from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    return router

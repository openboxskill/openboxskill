"""Run cancellation, durable status, and process-local approval routes."""

from __future__ import annotations

import asyncio
from dataclasses import asdict
from threading import Event
from typing import Any

from ag_ui.core import RunErrorEvent, RunFinishedEvent, StateSnapshotEvent
from ag_ui.encoder import EventEncoder
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import StreamingResponse

from core.execution.cancellation import AgentRunCancelled
from web.dependencies import AppServices, _serialize_state
from web.schemas import ApprovalDecisionRequest
from web.sse import SseEventBuffer, encode_graph_event


def create_run_control_router(services: AppServices) -> APIRouter:
    router = APIRouter()
    run_registry = services.run_registry

    @router.post("/api/runs/{run_id}/stop")
    def stop_run(run_id: str) -> dict[str, Any]:
        if not run_registry.cancel(run_id):
            raise HTTPException(status_code=404, detail="Active run not found")
        runtime = run_registry.runtime_for(run_id) or services.container.runtime
        runtime.approval_broker.cancel_run(run_id)
        return {"status": "stopping", "run_id": run_id}

    @router.get("/api/runs/{run_id}")
    async def run_status(run_id: str) -> dict[str, Any]:
        runtime = run_registry.runtime_for(run_id) or services.container.runtime
        status = await runtime.checkpoints.get_status_by_run_id(run_id)
        if status is None:
            raise HTTPException(status_code=404, detail="Run not found")
        if runtime.approval_broker.pending(run_id):
            status["status"] = "waiting"
        return status

    @router.get("/api/approvals")
    async def approvals(
        run_id: str | None = Query(default=None, max_length=200),
    ) -> dict[str, Any]:
        if run_id is not None:
            runtime = run_registry.runtime_for(run_id) or services.container.runtime
            brokers = [runtime.approval_broker]
        else:
            runtimes = [services.container.runtime, *run_registry.active_runtimes()]
            brokers = []
            seen: set[int] = set()
            for runtime in runtimes:
                broker = runtime.approval_broker
                if id(broker) in seen:
                    continue
                seen.add(id(broker))
                brokers.append(broker)
        items = [asdict(item) for broker in brokers for item in broker.pending(run_id)]
        store = services.container.runtime.approval_store
        interrupted = []
        for item in store.list_interrupted(run_id):
            status = await services.container.runtime.checkpoints.get_status_by_run_id(
                item.run_id
            )
            if status is not None and status["status"] == "recoverable":
                interrupted.append(asdict(item))
        return {
            "pending": items,
            "recoverable": interrupted,
            "count": len(items),
            "recoverable_count": len(interrupted),
            "persistence": "durable_reapproval",
        }

    @router.post("/api/runs/{run_id}/approvals/{approval_id}")
    def resolve_approval(
        run_id: str,
        approval_id: str,
        payload: ApprovalDecisionRequest,
    ) -> dict[str, Any]:
        runtime = run_registry.runtime_for(run_id) or services.container.runtime
        status = runtime.approval_broker.resolve_for_run(
            approval_id,
            run_id,
            payload.approved,
        )
        if status in {"not_found", "ended"}:
            raise HTTPException(
                status_code=404,
                detail="Pending approval not found for this run",
            )
        if status == "conflict":
            raise HTTPException(
                status_code=409,
                detail="Approval was already resolved differently",
            )
        return {
            "ok": True,
            "status": status,
            "run_id": run_id,
            "approval_id": approval_id,
            "decision": "approved" if payload.approved else "denied",
        }

    @router.post("/api/runs/{run_id}/approvals/{approval_id}/resume")
    async def resume_interrupted_approval(
        run_id: str,
        approval_id: str,
        request: Request,
    ) -> StreamingResponse:
        """Resume the original checkpoint; never reuse the interrupted approval."""
        current = services.container.runtime
        approval = current.approval_store.get(approval_id)
        if (
            approval is None
            or approval.run_id != run_id
            or approval.status != "interrupted"
            or not approval.thread_id
        ):
            raise HTTPException(status_code=404, detail="Interrupted approval not found")
        status = await current.checkpoints.get_status_by_run_id(run_id)
        if status is None or status["status"] != "recoverable":
            raise HTTPException(status_code=409, detail="Run is not recoverable")
        if services.run_registry.contains(run_id):
            raise HTTPException(status_code=409, detail="Run is already active")
        saved = current.context_engine.sessions.load(approval.thread_id)
        if not saved.get("updated_at"):
            raise HTTPException(status_code=404, detail="Task not found")

        encoder = EventEncoder()

        async def event_stream():
            cancellation_event = Event()
            lease = None
            runtime = None
            registered = False
            claimed_queue = False
            workflow: asyncio.Task[None] | None = None
            progress_events = SseEventBuffer(services.settings.sse_queue_max_events)
            result_box: dict[str, Any] = {}
            try:
                lease = await services.container.acquire_runtime()
                runtime = lease.runtime
                durable = runtime.approval_store.get(approval_id)
                checkpoint = await runtime.checkpoints.get_status_by_run_id(run_id)
                if (
                    durable is None
                    or durable.run_id != run_id
                    or durable.thread_id != approval.thread_id
                    or durable.status != "interrupted"
                    or checkpoint is None
                    or checkpoint["status"] != "recoverable"
                    or services.run_registry.contains(run_id)
                ):
                    raise RuntimeError("Interrupted approval is no longer recoverable")
                if not services.message_queue.begin_run_if_idle(approval.thread_id):
                    raise RuntimeError("Task already has an active run")
                claimed_queue = True
                services.run_registry.register(
                    run_id,
                    cancellation_event,
                    runtime=runtime,
                    generation=lease.generation,
                )
                registered = True
                if not runtime.approval_store.set_status(
                    approval_id,
                    "resume_requested",
                    expected=("interrupted",),
                ):
                    raise RuntimeError("Interrupted approval was already resumed")

                session = runtime.context_engine.sessions.load(approval.thread_id)
                metadata = session["metadata"]
                state = session.get("state") or {}
                project_context = state.get("project_context") or {}
                user_input = next(
                    (
                        str(message.get("content") or "").strip()
                        for message in reversed(session.get("messages") or [])
                        if message.get("role") == "user"
                        and str(message.get("content") or "").strip()
                    ),
                    "继续恢复任务",
                )
                loop = asyncio.get_running_loop()

                def enqueue_progress(event: dict[str, Any]) -> None:
                    try:
                        in_owner_loop = asyncio.get_running_loop() is loop
                    except RuntimeError:
                        in_owner_loop = False
                    if in_owner_loop:
                        progress_events.offer(event)
                    else:
                        loop.call_soon_threadsafe(progress_events.offer, event)

                async def produce() -> None:
                    try:
                        result_box["state"] = await runtime.ainvoke(
                            user_input,
                            thread_id=approval.thread_id,
                            incoming_messages=session.get("messages") or [],
                            project_context=project_context,
                            collaboration_mode=metadata.get("collaboration_mode", "build"),
                            task_permissions=metadata.get("task_permissions"),
                            progress_callback=enqueue_progress,
                            cancellation_event=cancellation_event,
                            run_id=run_id,
                        )
                    except (Exception, asyncio.CancelledError) as exc:  # noqa: BLE001
                        result_box["error"] = exc
                    finally:
                        await asyncio.sleep(0)
                        progress_events.offer({"type": "_workflow_finished"})

                workflow = asyncio.create_task(produce(), name=f"bigbox-resume-{run_id}")
                services.run_registry.bind_task(run_id, workflow)
                disconnected = False
                while True:
                    if await request.is_disconnected():
                        disconnected = True
                        services.run_registry.cancel(run_id)
                        runtime.approval_broker.cancel_run(run_id)
                        break
                    try:
                        progress = await asyncio.wait_for(progress_events.get(), timeout=0.25)
                    except TimeoutError:
                        continue
                    if progress.get("type") == "_workflow_finished":
                        break
                    yield encode_graph_event(
                        encoder,
                        progress,
                        thread_id=approval.thread_id,
                        run_id=run_id,
                        parent_run_id=None,
                    )
                if disconnected:
                    return
                await workflow
                error = result_box.get("error")
                if isinstance(error, asyncio.CancelledError):
                    raise AgentRunCancelled("任务已停止")
                if isinstance(error, BaseException):
                    raise error
                public_state = _serialize_state(result_box["state"])
                yield encoder.encode(StateSnapshotEvent(snapshot=public_state))
                yield encoder.encode(
                    RunFinishedEvent(
                        thread_id=approval.thread_id,
                        run_id=run_id,
                        result=public_state,
                    )
                )
            except Exception as exc:  # noqa: BLE001 - streaming protocol boundary
                if runtime is not None:
                    runtime.approval_store.set_status(
                        approval_id,
                        "interrupted",
                        expected=("resume_requested",),
                    )
                yield encoder.encode(
                    RunErrorEvent(
                        message=f"Resume failed: {type(exc).__name__}",
                        code=type(exc).__name__,
                    )
                )
            finally:
                if runtime is not None and workflow is not None and not workflow.done():
                    services.run_registry.cancel(run_id)
                    runtime.approval_broker.cancel_run(run_id)
                    try:
                        await asyncio.wait_for(
                            workflow,
                            timeout=services.settings.run_cancel_timeout_seconds,
                        )
                    except (TimeoutError, asyncio.CancelledError):
                        pass
                if registered:
                    services.run_registry.pop(run_id)
                if claimed_queue:
                    services.message_queue.finish_run(approval.thread_id)
                if lease is not None:
                    await services.container.release_runtime(lease)

        return StreamingResponse(
            event_stream(),
            media_type=encoder.get_content_type(),
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    return router

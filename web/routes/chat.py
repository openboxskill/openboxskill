"""Chat, AG-UI, run-control, and approval routes."""

from __future__ import annotations

import asyncio
from dataclasses import asdict
from threading import Event
from typing import Any
from uuid import uuid4

from ag_ui.core import (
    CustomEvent,
    RunAgentInput,
    RunErrorEvent,
    RunFinishedEvent,
    StateSnapshotEvent,
)
from ag_ui.encoder import EventEncoder
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import StreamingResponse

from core.execution.cancellation import AgentRunCancelled
from core.safety.approval import ApprovalBroker
from web.dependencies import AppServices, _latest_user_text, _plain_messages, _serialize_state
from web.schemas import ApprovalDecisionRequest, ChatRequest
from web.sse import SseEventBuffer, encode_graph_event


def create_chat_router(services: AppServices) -> APIRouter:
    router = APIRouter()
    settings = services.settings
    attachment_store = services.attachment_store
    project_catalog = services.project_catalog
    run_registry = services.run_registry

    @router.post("/api/chat")
    async def chat(payload: ChatRequest, request: Request) -> dict[str, Any]:
        lease = None
        try:
            prepared_attachments = attachment_store.prepare(payload.attachment_ids[:8])
            project_context = project_catalog.normalize_context(payload.project_context)
            lease = await request.app.state.container.acquire_runtime()
            runtime = lease.runtime
            incoming_message = {
                "id": str(uuid4()),
                "role": "user",
                "content": payload.message.strip(),
            }
            runtime.context_engine.sessions.merge_and_save(
                payload.thread_id,
                [incoming_message],
                {
                    "task_type": "pending",
                    "agent": None,
                    "project_context": project_context,
                },
            )
            state = await runtime.ainvoke(
                payload.message.strip(),
                thread_id=payload.thread_id,
                incoming_messages=[incoming_message],
                attachments=prepared_attachments,
                project_context=project_context,
                approval_broker=ApprovalBroker(
                    timeout_seconds=settings.approval_timeout_seconds,
                    mode="auto_deny",
                ),
            )
            return _serialize_state(state)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(
                status_code=502,
                detail=f"Agent workflow failed: {type(exc).__name__}",
            ) from exc
        finally:
            if lease is not None:
                await request.app.state.container.release_runtime(lease)

    @router.post("/api/ag-ui")
    def ag_ui_stream(
        payload: RunAgentInput,
        request: Request,
    ) -> StreamingResponse:
        """Run Bigbox through the standard AG-UI SSE event protocol."""
        user_input = _latest_user_text(payload)
        attachment_ids = [str(item) for item in (payload.state or {}).get("attachment_ids", [])][:8]
        try:
            project_context = project_catalog.normalize_context(
                (payload.state or {}).get("project_context")
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if not user_input and not attachment_ids:
            raise HTTPException(
                status_code=422,
                detail="A user message or attachment is required",
            )
        if not user_input:
            user_input = "请分析这些附件。"
        try:
            prepared_attachments = attachment_store.prepare(attachment_ids)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        encoder = EventEncoder()
        incoming_messages = _plain_messages(payload)

        async def event_stream():
            cancellation_event = Event()
            lease = None
            runtime = None
            registered = False
            workflow: asyncio.Task[None] | None = None
            try:
                lease = await services.container.acquire_runtime()
                runtime = lease.runtime
                run_registry.register(
                    payload.run_id,
                    cancellation_event,
                    runtime=runtime,
                    generation=lease.generation,
                )
                registered = True
                progress_events = SseEventBuffer(settings.sse_queue_max_events)
                loop = asyncio.get_running_loop()
                result_box: dict[str, Any] = {}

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
                            thread_id=payload.thread_id,
                            incoming_messages=incoming_messages,
                            attachments=prepared_attachments,
                            project_context=project_context,
                            progress_callback=enqueue_progress,
                            cancellation_event=cancellation_event,
                            run_id=payload.run_id,
                        )
                    except (Exception, asyncio.CancelledError) as exc:  # noqa: BLE001
                        result_box["error"] = exc
                    finally:
                        await asyncio.sleep(0)
                        progress_events.offer({"type": "_workflow_finished"})

                workflow = asyncio.create_task(
                    produce(),
                    name=f"bigbox-run-{payload.run_id}",
                )
                run_registry.bind_task(payload.run_id, workflow)
                disconnected = False
                while True:
                    if await request.is_disconnected():
                        disconnected = True
                        run_registry.cancel(payload.run_id)
                        runtime.approval_broker.cancel_run(payload.run_id)
                        break
                    try:
                        progress = await asyncio.wait_for(
                            progress_events.get(),
                            timeout=0.25,
                        )
                    except TimeoutError:
                        continue
                    if progress.get("type") == "_workflow_finished":
                        break
                    yield encode_graph_event(
                        encoder,
                        progress,
                        thread_id=payload.thread_id,
                        run_id=payload.run_id,
                        parent_run_id=payload.parent_run_id,
                    )
                if disconnected:
                    try:
                        await asyncio.wait_for(
                            workflow,
                            timeout=settings.run_cancel_timeout_seconds,
                        )
                    except (TimeoutError, asyncio.CancelledError):
                        pass
                    return
                await workflow
                error = result_box.get("error")
                if isinstance(error, asyncio.CancelledError):
                    raise AgentRunCancelled("任务已由用户停止")
                if isinstance(error, BaseException):
                    raise error
                state = result_box["state"]
                public_state = _serialize_state(state)
                yield encoder.encode(StateSnapshotEvent(snapshot=public_state))
                yield encoder.encode(
                    RunFinishedEvent(
                        thread_id=payload.thread_id,
                        run_id=payload.run_id,
                        result=public_state,
                    )
                )
            except AgentRunCancelled:
                yield encoder.encode(
                    CustomEvent(
                        name="bigbox.progress",
                        value={"type": "cancelled", "message": "任务已停止"},
                    )
                )
                yield encoder.encode(RunErrorEvent(message="任务已停止", code="cancelled"))
            except Exception as exc:  # noqa: BLE001 - protocol boundary
                yield encoder.encode(
                    RunErrorEvent(
                        message=f"Agent workflow failed: {type(exc).__name__}",
                        code=type(exc).__name__,
                    )
                )
            finally:
                if runtime is not None and workflow is not None and not workflow.done():
                    run_registry.cancel(payload.run_id)
                    runtime.approval_broker.cancel_run(payload.run_id)
                    try:
                        await asyncio.wait_for(
                            workflow,
                            timeout=settings.run_cancel_timeout_seconds,
                        )
                    except (TimeoutError, asyncio.CancelledError):
                        pass
                if registered:
                    run_registry.pop(payload.run_id)
                if lease is not None:
                    await services.container.release_runtime(lease)

        return StreamingResponse(
            event_stream(),
            media_type=encoder.get_content_type(),
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    @router.post("/api/runs/{run_id}/stop")
    def stop_run(run_id: str) -> dict[str, Any]:
        """Request cooperative cancellation for one active AG-UI run."""
        if not run_registry.cancel(run_id):
            raise HTTPException(status_code=404, detail="Active run not found")
        runtime = run_registry.runtime_for(run_id) or services.container.runtime
        request_broker = runtime.approval_broker
        request_broker.cancel_run(run_id)
        return {"status": "stopping", "run_id": run_id}

    @router.get("/api/runs/{run_id}")
    async def run_status(run_id: str, request: Request) -> dict[str, Any]:
        """Return durable run status without exposing checkpoint payloads."""
        runtime = run_registry.runtime_for(run_id) or services.container.runtime
        status = await runtime.checkpoints.get_status_by_run_id(run_id)
        if status is None:
            raise HTTPException(status_code=404, detail="Run not found")
        if runtime.approval_broker.pending(run_id):
            status["status"] = "waiting"
        return status

    @router.get("/api/approvals")
    def approvals(
        request: Request,
        run_id: str | None = Query(default=None, max_length=200),
    ) -> dict[str, Any]:
        """Return only approvals still pending in this process."""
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
        items = [
            asdict(item)
            for broker in brokers
            for item in broker.pending(run_id)
        ]
        return {
            "pending": items,
            "count": len(items),
            "persistence": "process_only",
        }

    @router.post("/api/runs/{run_id}/approvals/{approval_id}")
    def resolve_approval(
        run_id: str,
        approval_id: str,
        payload: ApprovalDecisionRequest,
        request: Request,
    ) -> dict[str, Any]:
        """Resolve a pending approval with run ownership and conflict checks."""
        runtime = run_registry.runtime_for(run_id) or services.container.runtime
        broker = runtime.approval_broker
        status = broker.resolve_for_run(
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

    return router

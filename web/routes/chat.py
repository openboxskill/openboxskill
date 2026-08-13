"""Chat and AG-UI streaming routes."""

from __future__ import annotations

import asyncio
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
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse

from context.message_queue import MessageQueueMutationBusy
from core.execution.cancellation import AgentRunCancelled
from core.safety.approval import ApprovalBroker
from web.dependencies import AppServices, _latest_user_text, _plain_messages, _serialize_state
from web.schemas import ChatRequest, QueueChatRequest
from web.sse import SseEventBuffer, encode_graph_event


def create_chat_router(services: AppServices) -> APIRouter:
    router = APIRouter()
    settings = services.settings
    attachment_store = services.attachment_store
    project_catalog = services.project_catalog
    run_registry = services.run_registry
    message_queue = services.message_queue

    async def invoke_chat_message(
        *,
        thread_id: str,
        message: str,
        attachment_ids: list[str],
        project_context: dict[str, Any] | None = None,
        quote: dict[str, Any] | None = None,
        queued_at: str | None = None,
    ) -> dict[str, Any]:
        lease = None
        try:
            prepared_attachments = attachment_store.prepare(attachment_ids[:8])
            normalized_project_context = project_catalog.normalize_context(project_context)
            lease = await services.container.acquire_runtime()
            runtime = lease.runtime
            profile_default = services.project_profiles.configured_mode_for_context(
                normalized_project_context
            )
            profile_project_path = normalized_project_context.get("source_project_path") or (
                normalized_project_context.get("project_path")
            )
            session_state = runtime.context_engine.sessions.resolve_collaboration_mode(
                thread_id,
                project_default=profile_default,
                project_path=profile_project_path,
            )
            collaboration_mode = session_state["metadata"]["collaboration_mode"]
            task_permissions = session_state["metadata"].get("task_permissions")
            user_input = message.strip()
            if not user_input and prepared_attachments:
                user_input = "请分析这些附件。"
            incoming_message: dict[str, Any] = {
                "id": str(uuid4()),
                "role": "user",
                "content": user_input,
            }
            if quote is not None:
                incoming_message["quote"] = quote
            if queued_at is not None:
                incoming_message["queued_at"] = queued_at
            runtime.context_engine.sessions.merge_and_save(
                thread_id,
                [incoming_message],
                {
                    "task_type": "pending",
                    "agent": None,
                    "project_context": normalized_project_context,
                    "collaboration_mode": collaboration_mode,
                },
            )
            return await runtime.ainvoke(
                user_input,
                thread_id=thread_id,
                incoming_messages=[incoming_message],
                attachments=prepared_attachments,
                project_context=normalized_project_context,
                approval_broker=ApprovalBroker(
                    timeout_seconds=settings.approval_timeout_seconds,
                    mode="auto_deny",
                ),
                collaboration_mode=collaboration_mode,
                task_permissions=task_permissions,
            )
        finally:
            if lease is not None:
                await services.container.release_runtime(lease)

    async def drain_after_run(thread_id: str) -> None:
        await services.container.drain_message_queue(thread_id)

    services.container.set_queued_message_handler(invoke_chat_message)

    @router.post("/api/chat")
    async def chat(payload: ChatRequest, request: Request) -> dict[str, Any]:
        del request
        try:
            message_queue.begin_run(payload.thread_id)
        except MessageQueueMutationBusy as exc:
            raise HTTPException(
                status_code=409,
                detail="Task lifecycle metadata is being changed; retry shortly",
            ) from exc
        try:
            state = await invoke_chat_message(
                thread_id=payload.thread_id,
                message=payload.message,
                attachment_ids=payload.attachment_ids,
                project_context=payload.project_context,
                quote=None if payload.quote is None else payload.quote.model_dump(),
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
            await drain_after_run(payload.thread_id)

    @router.post("/api/chat/queue")
    async def queue_chat(payload: QueueChatRequest) -> dict[str, Any]:
        attachment_ids = payload.attachments or []
        if not payload.message.strip() and not attachment_ids:
            raise HTTPException(
                status_code=422,
                detail="A user message or attachment is required",
            )
        queued_message: dict[str, Any] = {
            "session_id": payload.session_id,
            "message": payload.message,
            "attachments": attachment_ids,
        }
        if not message_queue.begin_run_if_idle(payload.session_id):
            try:
                position = message_queue.enqueue(payload.session_id, queued_message)
            except MessageQueueMutationBusy as exc:
                raise HTTPException(
                    status_code=409,
                    detail="Task lifecycle metadata is being changed; retry shortly",
                ) from exc
            return {
                "status": "queued",
                "position": position,
                "queued_at": queued_message["queued_at"],
            }
        try:
            state = await invoke_chat_message(
                thread_id=payload.session_id,
                message=payload.message,
                attachment_ids=attachment_ids,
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
            await drain_after_run(payload.session_id)

    @router.get("/api/chat/queue/{thread_id}")
    def get_chat_queue(thread_id: str) -> dict[str, Any]:
        queued = message_queue.peek(thread_id)
        if not queued:
            raise HTTPException(status_code=404, detail="Message queue not found")
        return {"queued": queued, "count": len(queued)}

    @router.delete("/api/chat/queue/{thread_id}")
    def clear_chat_queue(thread_id: str) -> dict[str, int]:
        if message_queue.size(thread_id) == 0:
            raise HTTPException(status_code=404, detail="Message queue not found")
        return {"cleared": message_queue.clear(thread_id)}

    @router.post("/api/ag-ui")
    def ag_ui_stream(
        payload: RunAgentInput,
        request: Request,
    ) -> StreamingResponse:
        """Run Bigbox through the standard AG-UI SSE event protocol."""
        if message_queue.is_mutating(payload.thread_id):
            raise HTTPException(
                status_code=409,
                detail="Task lifecycle metadata is being changed; retry shortly",
            )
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
            message_queue.begin_run(payload.thread_id)
            cancellation_event = Event()
            lease = None
            runtime = None
            registered = False
            workflow: asyncio.Task[None] | None = None
            try:
                lease = await services.container.acquire_runtime()
                runtime = lease.runtime
                profile_default = services.project_profiles.configured_mode_for_context(
                    project_context
                )
                profile_project_path = project_context.get("source_project_path") or (
                    project_context.get("project_path")
                )
                session_state = runtime.context_engine.sessions.resolve_collaboration_mode(
                        payload.thread_id,
                        project_default=profile_default,
                        project_path=profile_project_path,
                    )
                collaboration_mode = session_state["metadata"]["collaboration_mode"]
                task_permissions = session_state["metadata"].get("task_permissions")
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
                            collaboration_mode=collaboration_mode,
                            task_permissions=task_permissions,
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
                await drain_after_run(payload.thread_id)

        return StreamingResponse(
            event_stream(),
            media_type=encoder.get_content_type(),
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    return router

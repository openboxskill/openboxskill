"""FastAPI application for the local Bigbox AI operations console."""

from __future__ import annotations

from contextlib import asynccontextmanager
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from queue import Queue
from threading import Event, Lock, Thread
from typing import Any
from uuid import uuid4

from ag_ui.core import (
    CustomEvent,
    RunAgentInput,
    RunErrorEvent,
    RunFinishedEvent,
    RunStartedEvent,
    StateSnapshotEvent,
    StepFinishedEvent,
    StepStartedEvent,
    TextMessageContentEvent,
    TextMessageEndEvent,
    TextMessageStartEvent,
)
from ag_ui.encoder import EventEncoder
from dotenv import set_key
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator

from attachments.store import AttachmentStore
from capabilities.manager import CapabilityManager
from config.settings import Settings, get_settings
from core.approval import ApprovalBroker
from core.autonomy import build_execution_plan
from core.cancellation import AgentRunCancelled
from core.graph import AgentGraph, build_graph
from core.projects import ProjectCatalog
from core.router import AgentRouter
from mobile.connector.qwen_asr import transcribe_audio
from web.auth import (
    generate_session_token,
    valid_bearer_token,
    valid_index_token,
)

STATIC_DIR = Path(__file__).parent / "static"


class ChatRequest(BaseModel):
    """Validated input for one Agent run."""

    message: str = Field(min_length=1, max_length=20_000)
    attachment_ids: list[str] = Field(default_factory=list, max_length=8)
    thread_id: str = Field(default="remote-mobile", min_length=1, max_length=200)
    project_context: dict[str, Any] | None = None


class KnowledgeNoteRequest(BaseModel):
    """A user-explicit durable knowledge note."""

    content: str = Field(min_length=1, max_length=200_000)
    title: str | None = Field(default=None, max_length=120)
    source: str = Field(default="android", min_length=1, max_length=50)


class EnvironmentConfigRequest(BaseModel):
    """Base model for values persisted as one line in a dotenv file."""

    @field_validator("*")
    @classmethod
    def reject_line_breaks(cls, value: Any) -> Any:
        if isinstance(value, str) and ("\r" in value or "\n" in value):
            raise ValueError("Configuration values must be single-line")
        return value


class ModelConfigRequest(EnvironmentConfigRequest):
    """Safe subset of model settings editable from the local console."""

    provider: str
    model: str = Field(min_length=1, max_length=200)
    api_key: str | None = Field(default=None, max_length=500)
    reasoning_effort: str = "medium"
    temperature: float = Field(default=0.6, ge=0.0, le=2.0)


class IntegrationConfigRequest(EnvironmentConfigRequest):
    """Editable local execution and service integration settings."""

    enable_codex_tool: bool = True
    enable_factory_tool: bool = True
    factory_api_key: str | None = Field(default=None, max_length=500)
    factory_model: str | None = Field(default=None, max_length=200)
    factory_autonomy: str = "low"
    enable_kimi_tool: bool = True
    kimi_model: str | None = Field(default=None, max_length=200)
    enable_cursor_cloud_tool: bool = True
    cursor_api_key: str | None = Field(default=None, max_length=500)
    cursor_base_url: str = Field(max_length=500)
    cursor_model: str | None = Field(default=None, max_length=200)
    n8n_webhook_url: str | None = Field(default=None, max_length=1000)
    n8n_api_key: str | None = Field(default=None, max_length=500)


class AttachmentUploadRequest(BaseModel):
    """Base64 browser upload that avoids multipart runtime dependencies."""

    filename: str = Field(min_length=1, max_length=255)
    content_type: str = Field(default="", max_length=200)
    data_base64: str = Field(min_length=1)


class LocalAttachmentRequest(BaseModel):
    """Decrypted attachment staged by the loopback-only remote connector."""

    filename: str = Field(min_length=1, max_length=255)
    content_type: str = Field(default="", max_length=200)
    path: str = Field(min_length=1, max_length=2000)


class LocalVoiceRequest(BaseModel):
    """Encrypted voice recording decrypted by the loopback connector."""

    path: str = Field(min_length=1, max_length=2000)


class MobileProjectTreeRequest(BaseModel):
    """Project directory requested through the encrypted mobile connector."""

    project_path: str = Field(min_length=1, max_length=2000)
    relative_path: str = Field(default=".", min_length=1, max_length=2000)


class SkillToggleRequest(BaseModel):
    """Enable or disable one discovered Skill."""

    enabled: bool


class MCPServerRequest(BaseModel):
    """Validated MCP server definition stored by Bigbox."""

    name: str = Field(min_length=1, max_length=120)
    transport: str = Field(pattern="^(stdio|http|sse)$")
    command: str | None = Field(default=None, max_length=1000)
    args: list[str] = Field(default_factory=list, max_length=30)
    url: str | None = Field(default=None, max_length=2000)
    environment: dict[str, str] | None = None
    enabled: bool = True


class PermissionConfigRequest(BaseModel):
    """Local directories and command authority explicitly granted by the user."""

    roots: list[str] = Field(default_factory=list, max_length=30)
    command_mode: str = Field(pattern="^(off|controlled|full)$")
    manager_access: bool = True


class ApprovalDecisionRequest(BaseModel):
    """One explicit user decision for a pending tool approval."""

    approved: bool


class RuntimeContainer:
    """Lazily builds the graph so importing the web app has no side effects."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._runtime: AgentGraph | None = None
        self._lock = Lock()

    @property
    def runtime(self) -> AgentGraph:
        with self._lock:
            if self._runtime is None:
                self._runtime = build_graph(self.settings)
            return self._runtime

    def reset(self) -> None:
        """Discard the graph so the next request uses updated settings."""
        with self._lock:
            if self._runtime is not None:
                self._runtime.approval_broker.shutdown()
                self._runtime.memory.shutdown(
                    self.settings.mempalace_shutdown_timeout_seconds
                )
            self._runtime = None

    def start(self) -> None:
        """Build the runtime and recover durable background work."""
        self.runtime.memory.start()

    def shutdown(self) -> bool:
        """Bound shutdown by the configured memory-worker grace period."""
        with self._lock:
            if self._runtime is None:
                return True
            self._runtime.approval_broker.shutdown()
            return self._runtime.memory.shutdown(
                self.settings.mempalace_shutdown_timeout_seconds
            )


def _serialize_state(state: dict[str, Any]) -> dict[str, Any]:
    """Return the stable public response shape used by the browser."""
    return {
        "manager": state["manager_result"],
        "routing": {
            "task_type": state["task_type"],
            "selected_agent": state["selected_agent"],
            "reason": state["route_reason"],
        },
        "memory_hits": len(state.get("memory_context", [])),
        "context_stats": state.get("context_stats", {}),
        "autonomy": {
            "plan": state.get("execution_plan", {}),
            "iteration": state.get("iteration", 0),
            "trace": state.get("execution_trace", []),
            "verification": state.get("verification", {}),
        },
        "output": state["final_result"],
    }


def _latest_user_text(payload: RunAgentInput) -> str:
    """Extract the latest plain-text user message from an AG-UI request."""
    for message in reversed(payload.messages):
        if message.role == "user" and isinstance(message.content, str):
            return message.content.strip()
    return ""


def _plain_messages(payload: RunAgentInput) -> list[dict[str, str]]:
    """Convert AG-UI text messages into the persistent session shape."""
    return [
        {
            "id": message.id,
            "role": message.role,
            "content": message.content,
        }
        for message in payload.messages
        if message.role in {"user", "assistant"} and isinstance(message.content, str)
    ]


def _text_chunks(text: str, size: int = 48):
    """Split final text into readable AG-UI deltas."""
    for index in range(0, len(text), size):
        yield text[index : index + size]


def create_app(
    settings: Settings | None = None,
    env_path: str | Path = ".env",
    capability_manager: CapabilityManager | None = None,
    *,
    auth_token: str | None = None,
) -> FastAPI:
    """Create an isolated, testable Web Console application."""
    settings = settings or get_settings()
    container = RuntimeContainer(settings)
    attachment_store = AttachmentStore(settings.bigbox_memory_dir / "uploads")
    active_runs: dict[str, Event] = {}
    active_runs_lock = Lock()
    capability_manager = capability_manager or CapabilityManager(
        runtime_workspace=settings.resolved_agent_workspace
    )
    permission_roots = capability_manager.snapshot()["permissions"]["roots"]
    project_catalog = ProjectCatalog(
        permission_roots,
        settings.resolved_agent_workspace,
    )
    env_path = Path(env_path)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.container = container
        container.start()
        try:
            yield
        finally:
            container.shutdown()

    app = FastAPI(
        title="Bigbox AI Console",
        version=settings.app_version,
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
        redoc_url=None,
        lifespan=lifespan,
    )
    app.state.active_runs = active_runs
    app.state.active_runs_lock = active_runs_lock
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    @app.middleware("http")
    async def require_local_session_token(request: Request, call_next):
        if auth_token is None:
            return await call_next(request)
        path = request.url.path
        if path == "/":
            supplied = request.query_params.get("token")
            if supplied is not None and not valid_index_token(
                request,
                auth_token,
            ):
                return JSONResponse(
                    status_code=401,
                    content={"detail": "Missing or invalid local session token"},
                )
            return await call_next(request)
        if not path.startswith("/api/") or path == "/api/health":
            return await call_next(request)
        if not valid_bearer_token(request, auth_token):
            return JSONResponse(
                status_code=401,
                content={"detail": "Missing or invalid local session token"},
            )
        return await call_next(request)

    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/api/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/capabilities")
    def capabilities() -> dict[str, Any]:
        """Return discovered Skills and configured MCP servers."""
        return capability_manager.snapshot()

    @app.get("/api/projects")
    def projects() -> dict[str, Any]:
        """List recognizable projects inside user-authorized roots."""
        items = project_catalog.projects()
        return {"items": items, "count": len(items)}

    @app.get("/api/projects/tree")
    def project_tree(
        project_path: str = Query(min_length=1, max_length=2000),
        relative_path: str = Query(default=".", max_length=2000),
    ) -> dict[str, Any]:
        """Return one lazy directory level for desktop and mobile clients."""
        try:
            return project_catalog.tree(project_path, relative_path)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.put("/api/capabilities/permissions")
    def update_permissions(
        payload: PermissionConfigRequest,
        request: Request,
    ) -> dict[str, Any]:
        try:
            result = capability_manager.update_permissions(payload.model_dump())
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        request.app.state.container.reset()
        return result

    @app.put("/api/capabilities/skills/{skill_id}")
    def toggle_skill(
        skill_id: str,
        payload: SkillToggleRequest,
    ) -> dict[str, Any]:
        try:
            return capability_manager.set_skill_enabled(skill_id, payload.enabled)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/capabilities/mcp", status_code=201)
    def add_mcp(payload: MCPServerRequest) -> dict[str, Any]:
        try:
            return capability_manager.add_mcp_server(payload.model_dump())
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.put("/api/capabilities/mcp/{server_id}")
    def update_mcp(
        server_id: str,
        payload: MCPServerRequest,
    ) -> dict[str, Any]:
        try:
            return capability_manager.update_mcp_server(
                server_id,
                payload.model_dump(),
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.delete("/api/capabilities/mcp/{server_id}", status_code=204)
    def delete_mcp(server_id: str) -> None:
        try:
            capability_manager.delete_mcp_server(server_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/capabilities/mcp/{server_id}/test")
    def test_mcp(server_id: str) -> dict[str, Any]:
        try:
            return capability_manager.test_mcp_server(server_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/attachments")
    def upload_attachment(payload: AttachmentUploadRequest) -> dict[str, Any]:
        """Validate and stage one attachment for a later AG-UI run."""
        try:
            return attachment_store.save(
                payload.filename,
                payload.content_type,
                payload.data_base64,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.post("/api/attachments/local")
    def upload_local_attachment(payload: LocalAttachmentRequest) -> dict[str, Any]:
        """Accept only connector files inside Bigbox's dedicated staging folder."""
        allowed_root = (
            settings.bigbox_memory_dir.resolve().parent / "remote_downloads"
        ).resolve()
        source = Path(payload.path).resolve()
        if source.parent != allowed_root:
            raise HTTPException(status_code=403, detail="Local attachment path is forbidden")
        try:
            return attachment_store.save_path(
                payload.filename,
                payload.content_type,
                source,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.get("/api/attachments/{attachment_id}/content")
    def attachment_content(attachment_id: str) -> FileResponse:
        try:
            metadata, path = attachment_store.content(attachment_id)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return FileResponse(
            path,
            media_type=str(metadata["content_type"]),
            filename=str(metadata["name"]),
            content_disposition_type="inline",
        )

    @app.post("/api/transcribe")
    def transcribe_local_voice(payload: LocalVoiceRequest) -> dict[str, str]:
        allowed_root = (
            settings.bigbox_memory_dir.resolve().parent / "remote_downloads"
        ).resolve()
        source = Path(payload.path).resolve()
        if source.parent != allowed_root:
            raise HTTPException(status_code=403, detail="Local voice path is forbidden")
        if not settings.qwen_api_key:
            raise HTTPException(status_code=503, detail="Qwen ASR is not configured")
        try:
            return {
                "text": transcribe_audio(
                    source,
                    api_key=settings.qwen_api_key,
                    base_url=settings.qwen_base_url,
                )
            }
        except (OSError, ValueError, RuntimeError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.get("/api/status")
    def status(request: Request) -> dict[str, Any]:
        runtime = request.app.state.container.runtime
        return {
            "app": settings.app_name,
            "version": settings.app_version,
            "provider": settings.active_provider,
            "model": (
                settings.qwen_model
                if settings.active_provider == "qwen"
                else settings.openai_model
                if settings.active_provider == "openai"
                else "local-planner"
            ),
            "memory": runtime.memory.backend_name,
            "memory_details": runtime.memory.diagnostics(),
            "workspace": str(settings.resolved_agent_workspace),
            "agents": [
                "manager_agent",
                "knowledge_agent",
                "work_agent",
                "creative_agent",
            ],
            "capabilities": runtime.capabilities,
            "online": settings.online_mode,
        }

    @app.get("/api/usage")
    def usage(request: Request) -> dict[str, Any]:
        """Return privacy-safe local invocation totals."""
        summary = request.app.state.container.runtime.usage.summary()
        summary["provider_status"] = {
            "qwen": {
                "tokens": "exact",
                "quota": "console_only",
                "note": "Token 来自模型响应；套餐 Credits 需在 Token Plan 控制台查看",
            },
            "openai": {
                "tokens": "exact",
                "quota": "admin_api_required",
                "note": "Token 来自模型响应；组织用量需要 OpenAI Admin Key",
            },
            "codex": {
                "tokens": "per_run",
                "quota": "unavailable",
                "note": "新任务从 Codex JSONL 采集 Token；订阅剩余额度无公开 API",
            },
            "factory": {
                "tokens": "per_run",
                "quota": "analytics_api",
                "note": "从 Droid 输出采集；组织汇总可接 Factory Analytics API",
            },
            "kimi": {
                "tokens": "local_only",
                "quota": "interactive_only",
                "note": "当前 CLI 不在 prompt 输出 Token；额度可在 Kimi /usage 查看",
            },
            "cursor": {
                "tokens": "official_per_agent",
                "quota": "unavailable",
                "note": "Cloud Agent Token 来自官方 /usage；账户余额无公开接口",
            },
        }
        return summary

    @app.get("/api/model-config")
    def get_model_config() -> dict[str, Any]:
        provider = settings.llm_provider
        model = (
            settings.qwen_model
            if provider in {"qwen", "auto"}
            else settings.openai_model
            if provider == "openai"
            else "local-planner"
        )
        return {
            "provider": provider,
            "active_provider": settings.active_provider,
            "model": model,
            "reasoning_effort": settings.qwen_reasoning_effort,
            "temperature": (
                settings.qwen_temperature
                if provider in {"qwen", "auto"}
                else settings.openai_temperature
            ),
            "qwen_key_configured": bool(settings.qwen_api_key),
            "openai_key_configured": bool(settings.openai_api_key),
        }

    @app.put("/api/model-config")
    def update_model_config(
        payload: ModelConfigRequest,
        request: Request,
    ) -> dict[str, Any]:
        provider = payload.provider.casefold()
        if provider not in {"auto", "qwen", "openai", "local"}:
            raise HTTPException(status_code=422, detail="Unsupported provider")
        if payload.reasoning_effort not in {"low", "medium", "xhigh"}:
            raise HTTPException(status_code=422, detail="Unsupported reasoning effort")
        if provider == "qwen" and payload.temperature < 0.6:
            raise HTTPException(
                status_code=422,
                detail="Qwen3.8 temperature must be at least 0.6",
            )
        if provider in {"qwen", "openai"} and payload.model == "local-planner":
            raise HTTPException(
                status_code=422,
                detail="local-planner is only valid for the local provider",
            )

        settings.llm_provider = provider
        env_values = {"LLM_PROVIDER": provider}
        if provider in {"qwen", "auto"}:
            settings.qwen_model = payload.model
            settings.qwen_reasoning_effort = payload.reasoning_effort
            settings.qwen_temperature = payload.temperature
            env_values.update(
                {
                    "QWEN_MODEL": payload.model,
                    "QWEN_REASONING_EFFORT": payload.reasoning_effort,
                    "QWEN_TEMPERATURE": str(payload.temperature),
                }
            )
            if payload.api_key:
                settings.qwen_api_key = payload.api_key
                env_values["QWEN_API_KEY"] = payload.api_key
        elif provider == "openai":
            settings.openai_model = payload.model
            settings.openai_temperature = payload.temperature
            env_values.update(
                {
                    "OPENAI_MODEL": payload.model,
                    "OPENAI_TEMPERATURE": str(payload.temperature),
                }
            )
            if payload.api_key:
                settings.openai_api_key = payload.api_key
                env_values["OPENAI_API_KEY"] = payload.api_key

        env_path.touch(exist_ok=True)
        for key, value in env_values.items():
            set_key(str(env_path), key, value, quote_mode="never")
        request.app.state.container.reset()
        return {
            "status": "saved",
            "active_provider": settings.active_provider,
            "key_updated": bool(payload.api_key),
        }

    @app.get("/api/integration-config")
    def get_integration_config() -> dict[str, Any]:
        return {
            "enable_codex_tool": settings.enable_codex_tool,
            "codex_available": bool(
                "delegate_to_codex"
                in container.runtime.capabilities.get("work_agent", [])
            ),
            "enable_factory_tool": settings.enable_factory_tool,
            "factory_key_configured": bool(settings.factory_api_key),
            "factory_model": settings.factory_model or "",
            "factory_autonomy": settings.factory_autonomy,
            "factory_available": bool(
                "delegate_to_factory_droid"
                in container.runtime.capabilities.get("work_agent", [])
            ),
            "enable_kimi_tool": settings.enable_kimi_tool,
            "kimi_model": settings.kimi_model or "",
            "kimi_available": bool(
                "delegate_to_kimi_code"
                in container.runtime.capabilities.get("work_agent", [])
            ),
            "enable_cursor_cloud_tool": settings.enable_cursor_cloud_tool,
            "cursor_key_configured": bool(settings.cursor_api_key),
            "cursor_base_url": settings.cursor_base_url,
            "cursor_model": settings.cursor_model or "",
            "cursor_available": bool(
                "delegate_to_cursor_cloud"
                in container.runtime.capabilities.get("work_agent", [])
            ),
            "n8n_webhook_url": settings.n8n_webhook_url or "",
            "n8n_key_configured": bool(settings.n8n_api_key),
            "n8n_available": bool(
                "call_n8n_webhook"
                in container.runtime.capabilities.get("work_agent", [])
            ),
        }

    @app.put("/api/integration-config")
    def update_integration_config(
        payload: IntegrationConfigRequest,
        request: Request,
    ) -> dict[str, Any]:
        if payload.factory_autonomy not in {"low", "medium"}:
            raise HTTPException(status_code=422, detail="Unsupported Factory autonomy")
        if not payload.cursor_base_url.startswith("https://"):
            raise HTTPException(
                status_code=422,
                detail="Cursor Base URL must use HTTPS",
            )
        for value, label in (
            (payload.n8n_webhook_url, "n8n Webhook"),
            (payload.cursor_base_url, "Cursor Base URL"),
        ):
            if value and not value.startswith(("http://", "https://")):
                raise HTTPException(
                    status_code=422,
                    detail=f"{label} must be an HTTP(S) URL",
                )

        plain_values = {
            "ENABLE_CODEX_TOOL": payload.enable_codex_tool,
            "ENABLE_FACTORY_TOOL": payload.enable_factory_tool,
            "FACTORY_MODEL": payload.factory_model or "",
            "FACTORY_AUTONOMY": payload.factory_autonomy,
            "ENABLE_KIMI_TOOL": payload.enable_kimi_tool,
            "KIMI_MODEL": payload.kimi_model or "",
            "ENABLE_CURSOR_CLOUD_TOOL": payload.enable_cursor_cloud_tool,
            "CURSOR_BASE_URL": payload.cursor_base_url,
            "CURSOR_MODEL": payload.cursor_model or "",
            "N8N_WEBHOOK_URL": payload.n8n_webhook_url or "",
        }
        secret_values = {
            "FACTORY_API_KEY": payload.factory_api_key,
            "CURSOR_API_KEY": payload.cursor_api_key,
            "N8N_API_KEY": payload.n8n_api_key,
        }
        for field, value in {
            "enable_codex_tool": payload.enable_codex_tool,
            "enable_factory_tool": payload.enable_factory_tool,
            "factory_model": payload.factory_model or None,
            "factory_autonomy": payload.factory_autonomy,
            "enable_kimi_tool": payload.enable_kimi_tool,
            "kimi_model": payload.kimi_model or None,
            "enable_cursor_cloud_tool": payload.enable_cursor_cloud_tool,
            "cursor_base_url": payload.cursor_base_url,
            "cursor_model": payload.cursor_model or None,
            "n8n_webhook_url": payload.n8n_webhook_url or None,
        }.items():
            setattr(settings, field, value)
        for env_name, value in secret_values.items():
            if value:
                setattr(settings, env_name.casefold(), value)

        env_path.touch(exist_ok=True)
        for key, value in plain_values.items():
            set_key(str(env_path), key, str(value).lower() if isinstance(value, bool) else value, quote_mode="never")
        for key, value in secret_values.items():
            if value:
                set_key(str(env_path), key, value, quote_mode="never")
        request.app.state.container.reset()
        return {"status": "saved", "secrets_updated": [key for key, value in secret_values.items() if value]}

    @app.post("/api/chat")
    def chat(payload: ChatRequest, request: Request) -> dict[str, Any]:
        try:
            prepared_attachments = attachment_store.prepare(payload.attachment_ids[:8])
            project_context = project_catalog.normalize_context(payload.project_context)
            runtime = request.app.state.container.runtime
            incoming_message = {
                "id": str(uuid4()),
                "role": "user",
                "content": payload.message.strip(),
            }
            pending_messages = runtime.context_engine.sessions.merge_messages(
                payload.thread_id,
                [incoming_message],
            )
            runtime.context_engine.sessions.save(
                payload.thread_id,
                pending_messages,
                {
                    "task_type": "pending",
                    "agent": None,
                    "project_context": project_context,
                },
            )
            state = runtime.invoke(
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

    @app.post("/api/knowledge-notes", status_code=201)
    def save_knowledge_note(
        payload: KnowledgeNoteRequest,
        request: Request,
    ) -> dict[str, Any]:
        """Persist first locally, then enqueue the same note for semantic mining."""
        timestamp = datetime.now(UTC)
        title = (payload.title or "手机记录").strip() or "手机记录"
        safe_title = "".join(
            character if character.isalnum() or character in {"-", "_"} else "-"
            for character in title
        ).strip("-")[:60] or "note"
        filename = (
            f"{timestamp.strftime('%Y%m%dT%H%M%S%fZ')}-"
            f"{uuid4().hex[:8]}-{safe_title}.md"
        )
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

    @app.post("/api/mobile-history")
    def mobile_history(request: Request) -> dict[str, Any]:
        """Return the bounded authoritative phone thread to the local connector."""
        session = request.app.state.container.runtime.context_engine.sessions.load(
            "remote-mobile"
        )
        messages = [
            {
                "id": str(item.get("id") or uuid4()),
                "role": str(item.get("role")),
                "content": str(item.get("content", "")),
            }
            for item in session.get("messages", [])[-100:]
            if item.get("role") in {"user", "assistant"}
            and str(item.get("content", "")).strip()
        ]
        return {
            "type": "history",
            "messages": messages,
            "updated_at": session.get("updated_at"),
        }

    @app.post("/api/mobile-projects")
    def mobile_projects() -> dict[str, Any]:
        """Return the authorized project catalog through the encrypted connector."""
        items = project_catalog.projects()
        return {
            "type": "projects",
            "items": items,
            "count": len(items),
        }

    @app.post("/api/mobile-project-tree")
    def mobile_project_tree(payload: MobileProjectTreeRequest) -> dict[str, Any]:
        try:
            result = project_catalog.tree(payload.project_path, payload.relative_path)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"type": "project_tree", **result}

    @app.post("/api/ag-ui")
    def ag_ui_stream(
        payload: RunAgentInput,
        request: Request,
    ) -> StreamingResponse:
        """Run Bigbox through the standard AG-UI SSE event protocol."""
        user_input = _latest_user_text(payload)
        attachment_ids = [
            str(item)
            for item in (payload.state or {}).get("attachment_ids", [])
        ][:8]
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
        runtime = request.app.state.container.runtime
        incoming_messages = _plain_messages(payload)
        recent_context = runtime.context_engine.recent_messages(
            payload.thread_id,
            incoming_messages,
        )[:-1]
        route = AgentRouter().route_with_context(user_input, recent_context)
        preview_plan = build_execution_plan(user_input, route.task_type)
        message_id = str(uuid4())

        def event_stream():
            yield encoder.encode(
                RunStartedEvent(
                    thread_id=payload.thread_id,
                    run_id=payload.run_id,
                    parent_run_id=payload.parent_run_id,
                )
            )
            yield encoder.encode(StepStartedEvent(step_name="manager"))
            yield encoder.encode(
                CustomEvent(
                    name="bigbox.workflow",
                    value={"step": "manager", "state": "active"},
                )
            )
            yield encoder.encode(StepFinishedEvent(step_name="manager"))
            yield encoder.encode(StepStartedEvent(step_name="router"))
            yield encoder.encode(
                CustomEvent(
                    name="bigbox.routing",
                    value={
                        "task_type": route.task_type,
                        "selected_agent": route.agent_name,
                        "reason": route.reason,
                    },
                )
            )
            yield encoder.encode(StepFinishedEvent(step_name="router"))
            yield encoder.encode(StepStartedEvent(step_name="planner"))
            yield encoder.encode(
                CustomEvent(
                    name="bigbox.plan",
                    value=preview_plan,
                )
            )
            yield encoder.encode(StepFinishedEvent(step_name="planner"))
            yield encoder.encode(StepStartedEvent(step_name=route.agent_name))
            cancellation_event = Event()
            with active_runs_lock:
                active_runs[payload.run_id] = cancellation_event
            try:
                progress_events: Queue[dict[str, Any]] = Queue()
                result_box: dict[str, Any] = {}

                def run_workflow() -> None:
                    try:
                        result_box["state"] = runtime.invoke(
                            user_input,
                            thread_id=payload.thread_id,
                            incoming_messages=incoming_messages,
                            attachments=prepared_attachments,
                            project_context=project_context,
                            progress_callback=progress_events.put,
                            cancellation_event=cancellation_event,
                            run_id=payload.run_id,
                        )
                    except Exception as exc:  # noqa: BLE001 - worker boundary
                        result_box["error"] = exc
                    finally:
                        progress_events.put({"type": "_workflow_finished"})

                worker = Thread(
                    target=run_workflow,
                    name=f"bigbox-run-{payload.run_id}",
                    daemon=True,
                )
                worker.start()
                while True:
                    progress = progress_events.get()
                    if progress.get("type") == "_workflow_finished":
                        break
                    event_name = {
                        "approval_required": "bigbox.approval_request",
                        "approval_resolved": "bigbox.approval_resolved",
                    }.get(progress.get("type"), "bigbox.progress")
                    yield encoder.encode(
                        CustomEvent(name=event_name, value=progress)
                    )
                worker.join(timeout=1)
                if "error" in result_box:
                    raise result_box["error"]
                state = result_box["state"]
                public_state = _serialize_state(state)
                yield encoder.encode(
                    StepFinishedEvent(step_name=route.agent_name)
                )
                yield encoder.encode(StepStartedEvent(step_name="verifier"))
                yield encoder.encode(
                    CustomEvent(
                        name="bigbox.verification",
                        value={
                            **state.get("verification", {}),
                            "iteration": state.get("iteration", 0),
                        },
                    )
                )
                yield encoder.encode(StepFinishedEvent(step_name="verifier"))
                yield encoder.encode(StateSnapshotEvent(snapshot=public_state))
                yield encoder.encode(
                    TextMessageStartEvent(
                        message_id=message_id,
                        role="assistant",
                        name=state["selected_agent"],
                    )
                )
                for chunk in _text_chunks(state["final_result"]["result"]):
                    yield encoder.encode(
                        TextMessageContentEvent(
                            message_id=message_id,
                            delta=chunk,
                        )
                    )
                yield encoder.encode(TextMessageEndEvent(message_id=message_id))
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
                yield encoder.encode(
                    RunErrorEvent(message="任务已停止", code="cancelled")
                )
            except Exception as exc:  # noqa: BLE001 - protocol boundary
                yield encoder.encode(
                    RunErrorEvent(
                        message=f"Agent workflow failed: {type(exc).__name__}",
                        code=type(exc).__name__,
                    )
                )
            finally:
                with active_runs_lock:
                    active_runs.pop(payload.run_id, None)

        return StreamingResponse(
            event_stream(),
            media_type=encoder.get_content_type(),
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    @app.post("/api/runs/{run_id}/stop")
    def stop_run(run_id: str) -> dict[str, Any]:
        """Request cooperative cancellation for one active AG-UI run."""
        with active_runs_lock:
            cancellation_event = active_runs.get(run_id)
        if cancellation_event is None:
            raise HTTPException(status_code=404, detail="Active run not found")
        cancellation_event.set()
        request_broker = app.state.container.runtime.approval_broker
        request_broker.cancel_run(run_id)
        return {"status": "stopping", "run_id": run_id}

    @app.get("/api/approvals")
    def approvals(
        request: Request,
        run_id: str | None = Query(default=None, max_length=200),
    ) -> dict[str, Any]:
        """Return only approvals still pending in this process."""
        broker = request.app.state.container.runtime.approval_broker
        items = [asdict(item) for item in broker.pending(run_id)]
        return {
            "pending": items,
            "count": len(items),
            "persistence": "process_only",
        }

    @app.post("/api/runs/{run_id}/approvals/{approval_id}")
    def resolve_approval(
        run_id: str,
        approval_id: str,
        payload: ApprovalDecisionRequest,
        request: Request,
    ) -> dict[str, Any]:
        """Resolve a pending approval with run ownership and conflict checks."""
        broker = request.app.state.container.runtime.approval_broker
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

    @app.get("/api/history")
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
                item["source"] = (
                    "mobile" if thread_id.startswith("remote-mobile") else "desktop"
                )
            items.append(item)
        return {"items": items, "count": len(items)}

    @app.get("/api/sessions/{thread_id}")
    def session(thread_id: str, request: Request) -> dict[str, Any]:
        """Restore one complete persisted Context Engine thread."""
        return request.app.state.container.runtime.context_engine.sessions.load(
            thread_id
        )

    return app


_global_settings = get_settings()
_global_auth_token = (
    generate_session_token()
    if _global_settings.web_auth_enabled
    else None
)
app = create_app(_global_settings, auth_token=_global_auth_token)

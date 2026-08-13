"""Runtime status and editable local configuration routes."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request

from web.configuration import EnvFileTransaction, build_settings_candidate
from web.dependencies import AppServices
from web.runtime import RuntimeApplyError, RuntimeBusyError
from web.schemas import IntegrationConfigRequest, ModelConfigRequest


def create_config_router(services: AppServices) -> APIRouter:
    router = APIRouter()
    settings = services.settings
    container = services.container
    model_monitor = services.model_monitor
    env_path = services.env_path

    async def apply_candidate(
        candidate,
        env_values: dict[str, str],
        *,
        reason: str,
    ) -> dict[str, Any]:
        try:
            with EnvFileTransaction(env_path) as transaction:
                transaction.set_many(env_values)
                return await container.apply_settings(
                    candidate,
                    commit=transaction.commit,
                    reason=reason,
                )
        except RuntimeBusyError as exc:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "runtime_busy",
                    "message": "当前有任务正在运行，配置未保存；请在任务结束后重试。",
                    "active_leases": exc.active_leases,
                },
            ) from exc
        except RuntimeApplyError as exc:
            raise HTTPException(
                status_code=503,
                detail={
                    "code": "runtime_apply_failed",
                    "message": "新配置未能启用，已保留原配置。",
                    "stage": exc.stage,
                    "error_type": exc.error_type,
                    "rollback_failed": exc.rollback_failed,
                },
            ) from exc
        except OSError as exc:
            raise HTTPException(
                status_code=503,
                detail={
                    "code": "config_persistence_failed",
                    "message": "配置文件暂时无法写入，原配置未改变。",
                    "error_type": type(exc).__name__,
                },
            ) from exc

    @router.get("/api/status")
    def status(request: Request) -> dict[str, Any]:
        runtime = request.app.state.container.runtime
        model_runtime = model_monitor.snapshot(settings)
        return {
            "app": settings.app_name,
            "version": settings.app_version,
            "provider": model_runtime["effective_provider"],
            "model": model_runtime["effective_model"],
            "model_runtime": model_runtime,
            "provider_circuits": runtime.provider_circuit_status(),
            "memory": runtime.memory.backend_name,
            "memory_details": runtime.memory.diagnostics(),
            "goal_handoff_recovery": runtime.goal_handoff_recovery,
            "workspace": str(settings.resolved_agent_workspace),
            "agents": [
                "manager_agent",
                "knowledge_agent",
                "work_agent",
                "creative_agent",
            ],
            "capabilities": runtime.capabilities,
            "online": settings.online_mode,
            "runtime": container.diagnostics(),
        }

    @router.get("/api/model-config")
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
            "decision_model": settings.qwen_decision_model,
            "routing_mode": settings.model_routing_mode,
            "routing_long_context_ratio": settings.model_routing_long_context_ratio,
            "reasoning_effort": settings.qwen_reasoning_effort,
            "temperature": (
                settings.qwen_temperature
                if provider in {"qwen", "auto"}
                else settings.openai_temperature
            ),
            "qwen_key_configured": bool(settings.qwen_api_key),
            "openai_key_configured": bool(settings.openai_api_key),
            "runtime": container.diagnostics(),
            "model_runtime": model_monitor.snapshot(settings),
            "provider_circuits": container.runtime.provider_circuit_status(),
        }
    @router.post("/api/provider-circuits/{provider}/reset")
    def reset_provider_circuit(provider: str, request: Request) -> dict[str, Any]:
        if provider not in {"qwen", "openai"}:
            raise HTTPException(status_code=422, detail="Unsupported provider")
        runtime = request.app.state.container.runtime
        cleared = runtime.provider_circuits.reset(provider)
        return {
            "provider": provider,
            "cleared": cleared,
            "provider_circuits": runtime.provider_circuit_status(),
        }

    @router.post("/api/model-probe")
    async def probe_model() -> dict[str, Any]:
        lease = await container.acquire_runtime()
        try:
            return await model_monitor.probe(
                settings.model_copy(deep=True),
                generation=lease.generation,
                usage=lease.runtime.usage,
            )
        finally:
            await container.release_runtime(lease)

    @router.put("/api/model-config")
    async def update_model_config(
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
        if provider in {"qwen", "auto"} and payload.decision_model == "local-planner":
            raise HTTPException(
                status_code=422,
                detail="local-planner is not a Qwen decision model",
            )

        updates: dict[str, Any] = {"llm_provider": provider}
        env_values = {"LLM_PROVIDER": provider}
        if payload.routing_mode is not None:
            updates["model_routing_mode"] = payload.routing_mode
            env_values["MODEL_ROUTING_MODE"] = payload.routing_mode
        if payload.long_context_ratio is not None:
            updates["model_routing_long_context_ratio"] = payload.long_context_ratio
            env_values["MODEL_ROUTING_LONG_CONTEXT_RATIO"] = str(
                payload.long_context_ratio
            )
        if provider in {"qwen", "auto"}:
            updates.update(
                {
                    "qwen_model": payload.model,
                    **(
                        {"qwen_decision_model": payload.decision_model}
                        if payload.decision_model
                        else {}
                    ),
                    "qwen_reasoning_effort": payload.reasoning_effort,
                    "qwen_temperature": payload.temperature,
                }
            )
            env_values.update(
                {
                    "QWEN_MODEL": payload.model,
                    **(
                        {"QWEN_DECISION_MODEL": payload.decision_model}
                        if payload.decision_model
                        else {}
                    ),
                    "QWEN_REASONING_EFFORT": payload.reasoning_effort,
                    "QWEN_TEMPERATURE": str(payload.temperature),
                }
            )
            if payload.api_key:
                updates["qwen_api_key"] = payload.api_key
                env_values["QWEN_API_KEY"] = payload.api_key
        elif provider == "openai":
            updates.update(
                {
                    "openai_model": payload.model,
                    "openai_temperature": payload.temperature,
                }
            )
            env_values.update(
                {
                    "OPENAI_MODEL": payload.model,
                    "OPENAI_TEMPERATURE": str(payload.temperature),
                }
            )
            if payload.api_key:
                updates["openai_api_key"] = payload.api_key
                env_values["OPENAI_API_KEY"] = payload.api_key

        try:
            candidate = build_settings_candidate(settings, updates)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="Invalid model configuration") from exc
        transition = await apply_candidate(
            candidate,
            env_values,
            reason="model_config",
        )
        if transition["status"] == "applied":
            model_monitor.store.clear()
        return {
            **transition,
            "active_provider": settings.active_provider,
            "key_updated": (
                transition["status"] == "applied" and bool(payload.api_key)
            ),
        }

    @router.get("/api/integration-config")
    def get_integration_config() -> dict[str, Any]:
        return {
            "enable_codex_tool": settings.enable_codex_tool,
            "codex_available": bool(
                "delegate_to_codex" in container.runtime.capabilities.get("work_agent", [])
            ),
            "enable_factory_tool": settings.enable_factory_tool,
            "factory_key_configured": bool(settings.factory_api_key),
            "factory_model": settings.factory_model or "",
            "factory_autonomy": settings.factory_autonomy,
            "factory_available": bool(
                "delegate_to_factory_droid" in container.runtime.capabilities.get("work_agent", [])
            ),
            "enable_kimi_tool": settings.enable_kimi_tool,
            "kimi_model": settings.kimi_model or "",
            "kimi_available": bool(
                "delegate_to_kimi_code" in container.runtime.capabilities.get("work_agent", [])
            ),
            "enable_cursor_cloud_tool": settings.enable_cursor_cloud_tool,
            "cursor_key_configured": bool(settings.cursor_api_key),
            "cursor_base_url": settings.cursor_base_url,
            "cursor_model": settings.cursor_model or "",
            "cursor_available": bool(
                "delegate_to_cursor_cloud" in container.runtime.capabilities.get("work_agent", [])
            ),
            "n8n_webhook_url": settings.n8n_webhook_url or "",
            "n8n_key_configured": bool(settings.n8n_api_key),
            "n8n_available": bool(
                "call_n8n_webhook" in container.runtime.capabilities.get("work_agent", [])
            ),
            "runtime": container.diagnostics(),
        }

    @router.put("/api/integration-config")
    async def update_integration_config(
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

        plain_values: dict[str, str] = {
            "ENABLE_CODEX_TOOL": str(payload.enable_codex_tool).lower(),
            "ENABLE_FACTORY_TOOL": str(payload.enable_factory_tool).lower(),
            "FACTORY_MODEL": payload.factory_model or "",
            "FACTORY_AUTONOMY": payload.factory_autonomy,
            "ENABLE_KIMI_TOOL": str(payload.enable_kimi_tool).lower(),
            "KIMI_MODEL": payload.kimi_model or "",
            "ENABLE_CURSOR_CLOUD_TOOL": str(payload.enable_cursor_cloud_tool).lower(),
            "CURSOR_BASE_URL": payload.cursor_base_url,
            "CURSOR_MODEL": payload.cursor_model or "",
            "N8N_WEBHOOK_URL": payload.n8n_webhook_url or "",
        }
        secret_values = {
            "FACTORY_API_KEY": payload.factory_api_key,
            "CURSOR_API_KEY": payload.cursor_api_key,
            "N8N_API_KEY": payload.n8n_api_key,
        }
        updates: dict[str, Any] = {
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
        }
        secret_fields = {
            "FACTORY_API_KEY": "factory_api_key",
            "CURSOR_API_KEY": "cursor_api_key",
            "N8N_API_KEY": "n8n_api_key",
        }
        env_values = dict(plain_values)
        for env_name, value in secret_values.items():
            if not value:
                continue
            updates[secret_fields[env_name]] = value
            env_values[env_name] = value

        try:
            candidate = build_settings_candidate(settings, updates)
        except ValueError as exc:
            raise HTTPException(
                status_code=422,
                detail="Invalid integration configuration",
            ) from exc
        transition = await apply_candidate(
            candidate,
            env_values,
            reason="integration_config",
        )
        return {
            **transition,
            "secrets_updated": (
                [key for key, value in secret_values.items() if value]
                if transition["status"] == "applied"
                else []
            ),
        }

    return router

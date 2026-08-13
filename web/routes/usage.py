"""Local usage ledger summary, windowed stats, and suggestion routes."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request

from usage.aggregation import aggregate_windows
from usage.suggestions import build_suggestions
from web.dependencies import AppServices


def create_usage_router(services: AppServices) -> APIRouter:
    router = APIRouter()
    settings = services.settings

    @router.get("/api/usage")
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

    @router.get("/api/usage/stats")
    def usage_stats(request: Request) -> dict[str, Any]:
        """Windowed model-call aggregates rebuilt from the local ledger."""
        usage_manager = request.app.state.container.runtime.usage
        return aggregate_windows(usage_manager.path)

    @router.get("/api/usage/suggestions")
    def usage_suggestions(request: Request) -> dict[str, Any]:
        """Preview-only routing suggestions; never applied automatically."""
        usage_manager = request.app.state.container.runtime.usage
        stats = aggregate_windows(usage_manager.path)
        return build_suggestions(
            stats,
            current_policy=settings.model_routing_mode,
            current_long_context_ratio=settings.model_routing_long_context_ratio,
        )

    return router

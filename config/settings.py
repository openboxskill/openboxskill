"""Environment-backed settings for Bigbox AI Agent."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from config.version import APP_VERSION


class Settings(BaseSettings):
    """Central configuration loaded from environment variables and `.env`."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_name: str = "Bigbox-AI-Agent"
    app_version: str = APP_VERSION
    llm_provider: Literal["auto", "qwen", "openai", "local"] = "auto"
    qwen_api_key: str | None = None
    qwen_base_url: str = "https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1"
    qwen_model: str = "qwen3.8-max"
    qwen_decision_model: str = "qwen3.6-flash"
    model_routing_mode: Literal["quality", "balanced", "performance"] = "balanced"
    model_routing_long_context_ratio: float = Field(default=0.65, ge=0.1, le=1.0)
    qwen_reasoning_effort: Literal["low", "medium", "xhigh"] = "medium"
    qwen_temperature: float = Field(default=0.6, ge=0.6, le=2.0)
    openai_api_key: str | None = None
    openai_model: str = "gpt-4o-mini"
    openai_temperature: float = Field(default=0.2, ge=0.0, le=2.0)
    provider_circuit_half_open_lease_seconds: int = Field(default=30, ge=5, le=300)
    bigbox_memory_dir: Path = Path("memory/data")
    usage_log_path: Path = Path("logs/usage.jsonl")
    usage_log_max_bytes: int = Field(
        default=8 * 1024 * 1024,
        ge=64 * 1024,
        le=1024 * 1024 * 1024,
    )
    context_max_tokens: int = Field(default=8_000, ge=500, le=120_000)
    context_recent_item_tokens: int = Field(default=400, ge=50, le=8_000)
    context_memory_item_tokens: int = Field(default=300, ge=50, le=8_000)
    context_knowledge_item_tokens: int = Field(default=600, ge=50, le=16_000)
    context_tool_item_tokens: int = Field(default=800, ge=50, le=32_000)
    tool_output_retention_days: int = Field(default=7, ge=1, le=365)
    tool_output_single_file_max_bytes: int = Field(
        default=10 * 1024 * 1024,
        ge=1024,
        le=1024 * 1024 * 1024,
    )
    tool_output_total_max_bytes: int = Field(
        default=200 * 1024 * 1024,
        ge=1024,
        le=10 * 1024 * 1024 * 1024,
    )
    summary_shutdown_timeout_seconds: float = Field(default=5.0, ge=0.1, le=5.0)
    context_recent_messages: int = Field(default=12, ge=2, le=100)
    context_long_term_limit: int = Field(default=5, ge=0, le=50)
    context_knowledge_limit: int = Field(default=3, ge=0, le=20)
    knowledge_vector_enabled: bool = False
    knowledge_qdrant_mode: Literal["local", "remote"] = "local"
    knowledge_embedding_model: str = "BAAI/bge-small-zh-v1.5"
    memory_backend: Literal["auto", "local", "mempalace"] = "auto"
    mempalace_wing: str = "bigbox-personal"
    mempalace_palace_path: Path | None = None
    mempalace_python: Path | None = None
    mempalace_command: str = "mempalace"
    mempalace_background_ingest: bool = True
    mempalace_timeout_seconds: int = Field(default=120, ge=5, le=600)
    mempalace_shutdown_timeout_seconds: float = Field(default=5.0, ge=0.0, le=60.0)
    mempalace_wake_up_max_characters: int = Field(default=4_000, ge=0, le=20_000)
    database_url: str = "postgresql://postgres:change-me@localhost:5432/bigbox_agent"
    qdrant_url: str = "http://localhost:6333"
    qdrant_api_key: str | None = None
    n8n_webhook_url: str | None = None
    n8n_api_key: str | None = None
    agent_workspace: Path = Path(".")
    managed_worktree_root: Path | None = None
    managed_permission_policy_path: Path | None = None
    managed_hook_config_path: Path | None = None
    subagent_max_concurrency: int = Field(default=2, ge=1, le=4)
    subagent_max_per_run: int = Field(default=8, ge=1, le=20)
    enable_command_tools: bool = True
    enable_codex_tool: bool = True
    enable_factory_tool: bool = True
    factory_api_key: str | None = None
    factory_model: str | None = None
    factory_autonomy: Literal["low", "medium"] = "low"
    enable_kimi_tool: bool = True
    kimi_model: str | None = None
    enable_cursor_cloud_tool: bool = True
    enable_mcp_tools: bool = True
    mcp_connect_timeout_seconds: float = Field(default=10.0, ge=1.0, le=60.0)
    mcp_call_timeout_seconds: float = Field(default=30.0, ge=1.0, le=300.0)
    mcp_require_approval: bool = True
    interaction_driver_package_root: Path | None = None
    cursor_api_key: str | None = None
    cursor_base_url: str = "https://api.cursor.com"
    cursor_model: str | None = None
    approval_timeout_seconds: float = Field(default=120.0, ge=5.0, le=3600.0)
    approval_mode: Literal["gate", "auto_deny"] = "gate"
    org_remote_enabled: bool = False
    org_remote_base_url: str | None = None
    org_remote_recipient_public_key: str | None = None
    org_remote_timeout_seconds: float = Field(default=10.0, ge=1.0, le=60.0)
    checkpoint_enabled: bool = True
    action_ledger_enabled: bool = True
    checkpoint_retention_days: int = Field(default=14, ge=1, le=365)
    checkpoint_keep_runs_per_thread: int = Field(default=20, ge=1, le=500)
    goal_continuation_enabled: bool = True
    goal_continuation_poll_seconds: float = Field(default=2.0, ge=0.1, le=60.0)
    goal_continuation_delay_seconds: float = Field(default=1.0, ge=0.1, le=300.0)
    goal_continuation_busy_delay_seconds: float = Field(default=5.0, ge=0.1, le=300.0)
    goal_continuation_lease_seconds: float = Field(default=300.0, ge=10.0, le=3600.0)
    router_mode: Literal["rule", "shadow", "llm"] = "shadow"
    router_confidence_floor: float = Field(default=0.60, ge=0.0, le=1.0)
    decision_timeout_seconds: float = Field(default=15.0, ge=1.0, le=60.0)
    planner_mode: Literal["rule", "auto", "llm"] = "auto"
    verifier_mode: Literal["rule", "auto", "llm"] = "auto"
    sse_queue_max_events: int = Field(default=256, ge=16, le=10_000)
    run_cancel_timeout_seconds: float = Field(default=5.0, ge=0.1, le=60.0)
    log_level: str = "INFO"
    web_host: str = "127.0.0.1"
    web_port: int = Field(default=8000, ge=1, le=65535)
    web_auth_enabled: bool = True

    @property
    def online_mode(self) -> bool:
        """Whether a cloud-backed runtime can be created."""
        return self.active_provider != "local"

    @property
    def resolved_agent_workspace(self) -> Path:
        """Resolve the source workspace independently of a release-folder cwd."""
        configured = self.agent_workspace.expanduser()
        if configured.is_absolute() or configured != Path("."):
            return configured.resolve()
        current = Path.cwd().resolve()
        for candidate in (current, *current.parents):
            if (
                (candidate / "pyproject.toml").is_file()
                and (candidate / "main.py").is_file()
                and all(
                    (candidate / directory).is_dir() for directory in ("web", "memory", "config")
                )
            ):
                return candidate
        return current

    @property
    def active_provider(self) -> Literal["qwen", "openai", "local"]:
        """Resolve the configured provider with a safe fallback chain."""
        if self.llm_provider == "local":
            return "local"
        if self.llm_provider == "qwen":
            return "qwen" if self.qwen_api_key else "local"
        if self.llm_provider == "openai":
            return "openai" if self.openai_api_key else "local"
        if self.qwen_api_key:
            return "qwen"
        if self.openai_api_key:
            return "openai"
        return "local"

    @property
    def resolved_managed_worktree_root(self) -> Path:
        """Keep app-owned worktrees outside ordinary project checkouts by default."""
        configured = self.managed_worktree_root
        if configured is not None:
            return configured.expanduser().resolve()
        return (Path.home() / ".bigbox" / "worktrees").resolve()


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return a cached application settings object."""
    return Settings()

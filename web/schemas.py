"""Pydantic request schemas for the local Web API."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator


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
    read_only_tools: list[str] = Field(default_factory=list, max_length=100)
    enabled: bool = True


class PermissionConfigRequest(BaseModel):
    """Local directories and command authority explicitly granted by the user."""

    roots: list[str] = Field(default_factory=list, max_length=30)
    command_mode: str = Field(pattern="^(off|controlled|full)$")
    manager_access: bool = True


class ApprovalDecisionRequest(BaseModel):
    """One explicit user decision for a pending tool approval."""

    approved: bool


class GreenBottleDiagnoseRequest(BaseModel):
    """Read-only diagnostic request from the desktop Little Green Bottle."""

    thread_id: str = Field(default="desktop", min_length=1, max_length=128)


class GreenBottleApplyRequest(BaseModel):
    """One explicitly selected Little Green Bottle effect."""

    diagnosis_id: str = Field(min_length=1, max_length=120)
    effect: Literal["heal", "boost", "memory"]
    confirmed: bool = False

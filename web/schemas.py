"""Pydantic request schemas for the local Web API."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator


class QuoteRequest(BaseModel):
    """Optional reference attached to a newly sent chat message."""

    message_id: str = Field(min_length=1, max_length=200)
    snippet: str = Field(max_length=2_000)


class ChatRequest(BaseModel):
    """Validated input for one Agent run."""

    message: str = Field(min_length=1, max_length=20_000)
    attachment_ids: list[str] = Field(default_factory=list, max_length=8)
    thread_id: str = Field(default="remote-mobile", min_length=1, max_length=200)
    project_context: dict[str, Any] | None = None
    quote: QuoteRequest | None = None


class QueueChatRequest(BaseModel):
    """A chat message that may be deferred behind an active thread run."""

    session_id: str = Field(..., max_length=200)
    message: str = Field(default="", max_length=50_000)
    attachments: list[str] | None = None


class SessionMetadataRequest(BaseModel):
    """User-managed task metadata; omitted fields remain unchanged."""

    title: str | None = Field(default=None, max_length=120)
    pinned: bool | None = None
    archived: bool | None = None


class SessionForkRequest(BaseModel):
    """Destination identity and optional title for a local session fork."""

    thread_id: str = Field(
        min_length=1,
        max_length=128,
        pattern=r"^[A-Za-z0-9_.-]+$",
    )
    title: str | None = Field(default=None, max_length=120)


class SessionSidebarOrderRequest(BaseModel):
    """One relative task move; the server owns the complete lane order."""

    before_thread_id: str | None = Field(default=None, min_length=1, max_length=200)
    after_thread_id: str | None = Field(default=None, min_length=1, max_length=200)

    @model_validator(mode="after")
    def exactly_one_anchor(self) -> SessionSidebarOrderRequest:
        if (self.before_thread_id is None) == (self.after_thread_id is None):
            raise ValueError("Exactly one sidebar anchor is required")
        return self


class SessionProjectMovePreviewRequest(BaseModel):
    """Revision-bound target selection for a linked-object move preview."""

    expected_updated_at: str = Field(min_length=1, max_length=100)
    target_project_path: str | None = Field(default=None, min_length=1, max_length=2_000)
    target_project_id: str | None = Field(
        default=None,
        pattern=r"^project_[0-9a-f]{32}$",
    )
    target_project_host_id: str | None = Field(
        default=None,
        pattern=r"^host_[0-9a-f]{32}$",
    )
    target_portable_key: str | None = Field(
        default=None,
        pattern=r"^git_[0-9a-f]{64}$",
    )
    unbind: bool = False

    @model_validator(mode="after")
    def exactly_one_target(self) -> SessionProjectMovePreviewRequest:
        has_project = bool(
            self.target_project_path
            or self.target_project_id
            or self.target_portable_key
        )
        if self.unbind == has_project:
            raise ValueError("Choose exactly one target project or personal task")
        if self.target_project_host_id and not self.target_project_id:
            raise ValueError("A target host identity requires a target project identity")
        return self


class SessionProjectMoveRequest(SessionProjectMovePreviewRequest):
    """Explicit project move plus reviewed linked-object resolution choices."""

    move_id: str = Field(pattern=r"^project_move_[0-9a-f]{32}$")
    semantic_restart_goal: bool = False
    retarget_automations: bool = False
    remove_clean_worktrees: bool = False
    confirmed: Literal[True]


class SessionHandoffImportRequest(BaseModel):
    """A verified portable Session bundle and explicit import confirmation."""

    bundle: dict[str, Any]
    confirmed: bool = False


class CollaborationModeRequest(BaseModel):
    """Server-enforced per-task Plan or Build mode."""

    mode: Literal["plan", "build"]


class TaskPermissionRequest(BaseModel):
    """Narrowing permission overlay persisted with one task."""

    roots: list[str] = Field(default_factory=list, max_length=30)
    denied_paths: list[str] = Field(default_factory=list, max_length=100)
    read_only_paths: list[str] = Field(default_factory=list, max_length=100)
    allowed_commands: list[list[str]] = Field(default_factory=list, max_length=100)
    denied_commands: list[list[str]] = Field(default_factory=list, max_length=100)


class PermissionTemplateRequest(TaskPermissionRequest):
    """Named reusable copy of a task-level narrowing policy."""

    name: str = Field(min_length=1, max_length=80)


class PermissionSimulationRequest(BaseModel):
    tool_name: Literal[
        "list_workspace_files",
        "read_workspace_file",
        "write_workspace_file",
        "delete_workspace_path",
        "run_project_command",
    ]
    path: str | None = Field(default=None, max_length=1000)
    program: str | None = Field(default=None, max_length=500)
    arguments: list[str] = Field(default_factory=list, max_length=100)
    working_directory: str | None = Field(default=None, max_length=1000)


class GoalCadenceFields(BaseModel):
    """Optional per-Goal continuation cadence overrides."""

    continuation_interval_seconds: float | None = Field(
        default=None, ge=1.0, le=86_400.0
    )
    quiet_hours: dict[str, str] | None = None
    max_consecutive_rounds: int | None = Field(default=None, ge=1, le=100_000)
    max_daily_rounds: int | None = Field(default=None, ge=1, le=100_000)
    pause_conditions: list[str] | None = Field(default=None, max_length=4)


class GoalCreateRequest(GoalCadenceFields):
    """A durable outcome and its measurable completion contract."""

    objective: str = Field(min_length=1, max_length=20_000)
    success_criteria: list[str] = Field(default_factory=list, max_length=20)
    constraints: list[str] = Field(default_factory=list, max_length=20)
    auto_continue: bool = True


class GoalActionRequest(GoalCadenceFields):
    """A user-controlled Goal progress-row action."""

    action: Literal["pause", "resume", "edit", "clear", "configure"]
    objective: str | None = Field(default=None, max_length=20_000)
    success_criteria: list[str] | None = Field(default=None, max_length=20)
    constraints: list[str] | None = Field(default=None, max_length=20)


class GoalHandoffExportRequest(BaseModel):
    """Explicit confirmation before source Goal continuation is paused."""

    confirmed: bool = False


class GoalHandoffImportRequest(BaseModel):
    """A composite Session/Goal handoff and explicit target confirmation."""

    bundle: dict[str, Any]
    confirmed: bool = False


class SubagentHandoffImportRequest(BaseModel):
    """A Goal handoff carrying a subagent DAG payload, plus confirmation."""

    bundle: dict[str, Any]
    confirmed: bool = False


class SubagentActionRequest(BaseModel):
    """A user control signal for one live child execution."""

    action: Literal["pause", "resume", "cancel"]


class SubagentMessageRequest(BaseModel):
    """One bounded instruction delivered at the child's next safe boundary."""

    text: str = Field(min_length=1, max_length=4_000)


class SubagentSpawnRequest(BaseModel):
    """A bounded dynamic child inheriting an existing sibling's parent authority."""

    agent: Literal["manager_agent", "knowledge_agent", "work_agent", "creative_agent"]
    task_type: Literal["conversation", "research", "analysis", "coding", "writing", "automation"]
    request: str = Field(min_length=1, max_length=20_000)


class SubagentPeerMessageRequest(BaseModel):
    """One same-parent child-to-child mailbox message."""

    recipient_subagent_id: str = Field(min_length=1, max_length=100)
    text: str = Field(min_length=1, max_length=4_000)


class AutomationCreateRequest(BaseModel):
    """One recurring or one-time task using the normal thread execution path."""

    name: str = Field(min_length=1, max_length=120)
    prompt: str = Field(min_length=1, max_length=20_000)
    thread_id: str = Field(min_length=1, max_length=200)
    schedule: dict[str, Any]
    timezone: str = Field(default="Asia/Shanghai", min_length=1, max_length=100)
    project_context: dict[str, Any] | None = None
    max_retries: int = Field(default=2, ge=0, le=5)
    run_in_worktree: bool = False
    missed_run_policy: Literal["coalesce", "skip", "catch_up"] = "coalesce"
    missed_grace_seconds: int = Field(default=300, ge=0, le=604_800)
    max_catch_up_runs: int = Field(default=3, ge=1, le=20)
    archive_on_success: bool = False


class AutomationToggleRequest(BaseModel):
    """Pause or resume one scheduled task."""

    enabled: bool


class AutomationWakeRequest(BaseModel):
    """Explicitly register or remove the per-user operating-system wake task."""

    enabled: bool


class WorktreeCreateRequest(BaseModel):
    """Create one task-owned isolated Git worktree."""

    thread_id: str = Field(min_length=1, max_length=200)
    execution_id: str = Field(min_length=1, max_length=200)
    project_context: dict[str, Any]
    base_ref: str = Field(default="HEAD", min_length=1, max_length=200)


class WorktreePathsRequest(BaseModel):
    """Explicit repository-relative paths for staging state changes."""

    paths: list[str] = Field(min_length=1, max_length=200)


class WorktreeCommitRequest(BaseModel):
    """A normal, non-amend commit on the managed branch."""

    message: str = Field(min_length=1, max_length=4_000)


class WorktreePushRequest(BaseModel):
    """A non-force push of the exact managed branch."""

    remote: str = Field(default="origin", min_length=1, max_length=100)
    set_upstream: bool = True


class WorktreePullRequestRequest(BaseModel):
    """GitHub pull-request fields without credentials."""

    title: str = Field(min_length=1, max_length=250)
    body: str = Field(default="", max_length=20_000)
    base: str = Field(default="main", min_length=1, max_length=200)
    remote: str = Field(default="origin", min_length=1, max_length=100)
    head_remote: str | None = Field(default=None, min_length=1, max_length=100)
    draft: bool = False


class WorktreePullRequestUpdateRequest(BaseModel):
    """Explicit bounded PR metadata changes; omitted fields remain unchanged."""

    title: str | None = Field(default=None, min_length=1, max_length=250)
    body: str | None = Field(default=None, max_length=20_000)
    base: str | None = Field(default=None, min_length=1, max_length=200)
    remote: str = Field(default="origin", min_length=1, max_length=100)
    head_remote: str | None = Field(default=None, min_length=1, max_length=100)
    confirmed: Literal[True]

    @model_validator(mode="after")
    def at_least_one_change(self) -> WorktreePullRequestUpdateRequest:
        if self.title is None and self.body is None and self.base is None:
            raise ValueError("Provide at least one pull request field to update")
        return self


class WorktreePullRequestMergeRequest(BaseModel):
    """Head-bound merge confirmation without admin or force bypasses."""

    expected_head_oid: str = Field(pattern=r"^[0-9a-fA-F]{40}$")
    method: Literal["merge", "squash", "rebase"] = "squash"
    delete_branch: bool = False
    remote: str = Field(default="origin", min_length=1, max_length=100)
    head_remote: str | None = Field(default=None, min_length=1, max_length=100)
    confirmed: Literal[True]


class WorktreePullRequestQueueRequest(BaseModel):
    """Head-bound request for a repository-required merge queue."""

    expected_head_oid: str = Field(pattern=r"^[0-9a-fA-F]{40}$")
    remote: str = Field(default="origin", min_length=1, max_length=100)
    head_remote: str | None = Field(default=None, min_length=1, max_length=100)
    priority: Literal["normal", "front"] = "normal"
    confirmed: Literal[True]


class WorktreePullRequestBranchUpdateRequest(BaseModel):
    """Head-bound update of a PR branch from its base branch."""

    expected_head_oid: str = Field(pattern=r"^[0-9a-fA-F]{40}$")
    method: Literal["merge", "rebase"] = "merge"
    remote: str = Field(default="origin", min_length=1, max_length=100)
    head_remote: str | None = Field(default=None, min_length=1, max_length=100)
    confirmed: Literal[True]


class WorktreePullRequestDequeueRequest(BaseModel):
    """Head-bound confirmation for removing a PR from the merge queue."""

    expected_head_oid: str = Field(pattern=r"^[0-9a-fA-F]{40}$")
    remote: str = Field(default="origin", min_length=1, max_length=100)
    head_remote: str | None = Field(default=None, min_length=1, max_length=100)
    confirmed: Literal[True]


class WorktreePullRequestReviewThreadRequest(BaseModel):
    """Head-bound resolution state for one GraphQL review thread."""

    expected_head_oid: str = Field(pattern=r"^[0-9a-fA-F]{40}$")
    thread_id: str = Field(pattern=r"^[A-Za-z0-9_=-]{1,200}$")
    resolved: bool
    remote: str = Field(default="origin", min_length=1, max_length=100)
    head_remote: str | None = Field(default=None, min_length=1, max_length=100)
    confirmed: Literal[True]


class WorktreePullRequestFileViewedRequest(BaseModel):
    """Head-bound viewer state for one changed file."""

    expected_head_oid: str = Field(pattern=r"^[0-9a-fA-F]{40}$")
    path: str = Field(min_length=1, max_length=1_000)
    viewed: bool
    remote: str = Field(default="origin", min_length=1, max_length=100)
    head_remote: str | None = Field(default=None, min_length=1, max_length=100)
    confirmed: Literal[True]


class WorktreePullRequestMergeGroupRetryRequest(BaseModel):
    """Exact merge-group workflow failure selected from a fresh preview."""

    expected_head_oid: str = Field(pattern=r"^[0-9a-fA-F]{40}$")
    expected_merge_group_oid: str = Field(pattern=r"^[0-9a-fA-F]{40}$")
    workflow_run_id: int = Field(gt=0)
    expected_run_attempt: int = Field(gt=0)
    remote: str = Field(default="origin", min_length=1, max_length=100)
    head_remote: str | None = Field(default=None, min_length=1, max_length=100)
    confirmed: Literal[True]


class WorktreePullRequestCollaborationRequest(BaseModel):
    """Head-bound reviewer, label, and milestone changes."""

    expected_head_oid: str = Field(pattern=r"^[0-9a-fA-F]{40}$")
    add_reviewers: list[str] = Field(default_factory=list, max_length=50)
    remove_reviewers: list[str] = Field(default_factory=list, max_length=50)
    add_labels: list[str] = Field(default_factory=list, max_length=50)
    remove_labels: list[str] = Field(default_factory=list, max_length=50)
    milestone: str | None = Field(default=None, min_length=1, max_length=200)
    clear_milestone: bool = False
    remote: str = Field(default="origin", min_length=1, max_length=100)
    head_remote: str | None = Field(default=None, min_length=1, max_length=100)
    confirmed: Literal[True]

    @model_validator(mode="after")
    def at_least_one_collaboration_change(
        self,
    ) -> WorktreePullRequestCollaborationRequest:
        if not any(
            (
                self.add_reviewers,
                self.remove_reviewers,
                self.add_labels,
                self.remove_labels,
                self.milestone is not None,
                self.clear_milestone,
            )
        ):
            raise ValueError("Provide at least one pull request collaboration change")
        if self.milestone is not None and self.clear_milestone:
            raise ValueError("A milestone cannot be set and cleared in one update")
        return self


class WorktreePullRequestBatchItem(BaseModel):
    """Remote binding for one managed PR in a bounded batch."""

    worktree_id: str = Field(pattern=r"^worktree_[0-9a-f]{32}$")
    remote: str = Field(default="origin", min_length=1, max_length=100)
    head_remote: str | None = Field(default=None, min_length=1, max_length=100)


class WorktreePullRequestBatchStatusRequest(BaseModel):
    """Read-only batch status request."""

    items: list[WorktreePullRequestBatchItem] = Field(min_length=1, max_length=20)


class WorktreePullRequestBatchCollaborationItem(WorktreePullRequestBatchItem):
    """One independently head-bound collaboration update."""

    expected_head_oid: str = Field(pattern=r"^[0-9a-fA-F]{40}$")
    add_reviewers: list[str] = Field(default_factory=list, max_length=50)
    remove_reviewers: list[str] = Field(default_factory=list, max_length=50)
    add_labels: list[str] = Field(default_factory=list, max_length=50)
    remove_labels: list[str] = Field(default_factory=list, max_length=50)
    milestone: str | None = Field(default=None, min_length=1, max_length=200)
    clear_milestone: bool = False

    @model_validator(mode="after")
    def at_least_one_batch_change(self) -> WorktreePullRequestBatchCollaborationItem:
        if not any((self.add_reviewers, self.remove_reviewers, self.add_labels,
                    self.remove_labels, self.milestone is not None,
                    self.clear_milestone)):
            raise ValueError("Provide at least one pull request collaboration change")
        if self.milestone is not None and self.clear_milestone:
            raise ValueError("A milestone cannot be set and cleared in one update")
        return self


class WorktreePullRequestBatchCollaborationRequest(BaseModel):
    """Confirmed external batch with explicit partial-success semantics."""

    items: list[WorktreePullRequestBatchCollaborationItem] = Field(
        min_length=1, max_length=20
    )
    confirmed: Literal[True]


class WorktreePullRequestStackPlanRequest(BaseModel):
    """Explicit managed bindings used to preview one native GitHub stack."""

    items: list[WorktreePullRequestBatchItem] = Field(min_length=1, max_length=20)


class WorktreePullRequestStackRefreshItem(WorktreePullRequestBatchItem):
    """One previewed stack entry locked to its exact head."""

    expected_head_oid: str = Field(pattern=r"^[0-9a-fA-F]{40}$")


class WorktreePullRequestStackRefreshRequest(BaseModel):
    """Confirmed bottom-to-top refresh of a fully bound native stack."""

    items: list[WorktreePullRequestStackRefreshItem] = Field(min_length=1, max_length=20)
    method: Literal["merge", "rebase"] = "merge"
    confirmed: Literal[True]


class WorktreePullRequestStackConflictPreviewRequest(BaseModel):
    """Zero-write conflict preview for a fully bound native stack."""

    items: list[WorktreePullRequestStackRefreshItem] = Field(min_length=1, max_length=20)
    method: Literal["merge", "rebase"] = "merge"


class WorktreePullRequestConflictWorkspaceRequest(BaseModel):
    """Open or reuse the isolated conflict-resolution worktree for one PR."""

    remote: str = Field(default="origin", min_length=1, max_length=100)
    head_remote: str | None = Field(default=None, min_length=1, max_length=100)
    method: Literal["merge", "rebase"] = "merge"


class WorktreePullRequestConflictResolveRequest(BaseModel):
    """Verify a resolved conflict workspace; push requires explicit approval."""

    conflict_worktree_id: str = Field(pattern=r"^worktree_[0-9a-f]{32}$")
    expected_head_oid: str = Field(pattern=r"^[0-9a-fA-F]{40}$")
    remote: str = Field(default="origin", min_length=1, max_length=100)
    head_remote: str | None = Field(default=None, min_length=1, max_length=100)
    method: Literal["merge", "rebase"] = "merge"
    test_command: list[str] | None = Field(default=None, max_length=10)
    approved: bool = False
    refresh_items: list[WorktreePullRequestStackRefreshItem] | None = Field(
        default=None, max_length=20
    )
    refresh_method: Literal["merge", "rebase"] = "merge"


class AutomationUpdateRequest(BaseModel):
    """Editable scheduled-task definition fields."""

    name: str | None = Field(default=None, max_length=120)
    prompt: str | None = Field(default=None, max_length=20_000)
    schedule: dict[str, Any] | None = None
    timezone: str | None = Field(default=None, max_length=100)
    project_context: dict[str, Any] | None = None
    max_retries: int | None = Field(default=None, ge=0, le=5)
    run_in_worktree: bool | None = None
    missed_run_policy: Literal["coalesce", "skip", "catch_up"] | None = None
    missed_grace_seconds: int | None = Field(default=None, ge=0, le=604_800)
    max_catch_up_runs: int | None = Field(default=None, ge=1, le=20)
    archive_on_success: bool | None = None


class KnowledgeNoteRequest(BaseModel):
    """A user-explicit durable knowledge note."""

    content: str = Field(min_length=1, max_length=200_000)
    title: str | None = Field(default=None, max_length=120)
    source: str = Field(default="android", min_length=1, max_length=50)


class MemoryStatusRequest(BaseModel):
    """Explicit append-only memory status transition."""

    reason: str = Field(default="", max_length=500)


class ProfileFieldRequest(BaseModel):
    """One optimistic-concurrency user-profile field update."""

    value: Any
    expected_revision: int = Field(ge=0)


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
    decision_model: str | None = Field(default=None, min_length=1, max_length=200)
    routing_mode: Literal["quality", "balanced", "performance"] | None = None
    long_context_ratio: float | None = Field(default=None, ge=0.1, le=1.0)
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

    project_path: str | None = Field(default=None, min_length=1, max_length=2000)
    project_id: str | None = Field(default=None, pattern=r"^project_[0-9a-f]{32}$")
    project_host_id: str | None = Field(default=None, pattern=r"^host_[0-9a-f]{32}$")
    portable_key: str | None = Field(default=None, pattern=r"^git_[0-9a-f]{64}$")
    relative_path: str = Field(default=".", min_length=1, max_length=2000)


class ProjectProfileRequest(BaseModel):
    """Persist or reset a local default mode for one authorized project."""

    project_path: str = Field(min_length=1, max_length=2_000)
    default_mode: Literal["plan", "build"] | None


class ProjectGuidancePreviewRequest(BaseModel):
    """Deterministic AGENTS diff request bound to an observed revision."""

    project_path: str | None = Field(default=None, min_length=1, max_length=2_000)
    project_id: str | None = Field(default=None, pattern=r"^project_[0-9a-f]{32}$")
    project_host_id: str | None = Field(default=None, pattern=r"^host_[0-9a-f]{32}$")
    portable_key: str | None = Field(default=None, pattern=r"^git_[0-9a-f]{64}$")
    relative_path: str = Field(default=".", min_length=1, max_length=2_000)
    source_project_path: str | None = Field(default=None, max_length=2_000)
    source_project_id: str | None = Field(default=None, pattern=r"^project_[0-9a-f]{32}$")
    source_project_host_id: str | None = Field(default=None, pattern=r"^host_[0-9a-f]{32}$")
    source_portable_key: str | None = Field(default=None, pattern=r"^git_[0-9a-f]{64}$")
    filename: Literal["AGENTS.md", "AGENTS.override.md"]
    content: str = Field(min_length=1, max_length=32_768)
    expected_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    thread_id: str = Field(min_length=1, max_length=128)


class ProjectGuidanceApplyRequest(ProjectGuidancePreviewRequest):
    """Explicit confirmation for an already reviewable guidance edit."""

    confirmed: Literal[True]
    preview_token: str = Field(pattern=r"^guidance_preview_[0-9a-f]{32}$")


class ProjectGuidanceHistoryDeleteRequest(BaseModel):
    """Explicit destructive confirmation for one exact local version scope."""

    project_path: str | None = Field(default=None, min_length=1, max_length=2_000)
    project_id: str | None = Field(default=None, pattern=r"^project_[0-9a-f]{32}$")
    project_host_id: str | None = Field(default=None, pattern=r"^host_[0-9a-f]{32}$")
    portable_key: str | None = Field(default=None, pattern=r"^git_[0-9a-f]{64}$")
    relative_path: str = Field(default=".", min_length=1, max_length=2_000)
    filename: Literal["AGENTS.md", "AGENTS.override.md"]
    confirmed: Literal[True]


class ProjectGuidanceSyncExportRequest(BaseModel):
    """Explicit version selection for one portable rule exchange bundle."""

    project_path: str | None = Field(default=None, min_length=1, max_length=2_000)
    project_id: str | None = Field(default=None, pattern=r"^project_[0-9a-f]{32}$")
    project_host_id: str | None = Field(default=None, pattern=r"^host_[0-9a-f]{32}$")
    portable_key: str | None = Field(default=None, pattern=r"^git_[0-9a-f]{64}$")
    relative_path: str = Field(default=".", min_length=1, max_length=2_000)
    filename: Literal["AGENTS.md", "AGENTS.override.md"]
    base_version_id: str | None = Field(
        default=None, pattern=r"^guidance_version_[0-9a-f]{32}$"
    )
    base_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    base_current: bool = False
    share_content: str | None = Field(default=None, min_length=1, max_length=32_768)


class ProjectGuidanceSyncImportRequest(BaseModel):
    """One integrity-checked cross-host rule exchange bundle."""

    bundle: dict[str, Any]


class ProjectGuidanceSyncCommitRequest(BaseModel):
    """Explicit confirmation that commits a pending import through the editor."""

    resolved_content: str | None = Field(default=None, min_length=1, max_length=32_768)
    thread_id: str = Field(min_length=1, max_length=128)
    confirmed: Literal[True]


class ProjectGuidanceSyncDiscardRequest(BaseModel):
    """Explicit destructive confirmation for one pending import."""

    confirmed: Literal[True]


class ProjectIdentityBindingRequest(BaseModel):
    """Explicit cross-host mapping from one foreign reference to a local checkout."""

    source_host_id: str = Field(pattern=r"^host_[0-9a-f]{32}$")
    source_project_id: str = Field(pattern=r"^project_[0-9a-f]{32}$")
    portable_key: str = Field(pattern=r"^git_[0-9a-f]{64}$")
    local_project_id: str = Field(pattern=r"^project_[0-9a-f]{32}$")
    confirmed: Literal[True]


class ProjectIdentityBindingDeleteRequest(BaseModel):
    """Explicit removal of one exact foreign project mapping."""

    source_host_id: str = Field(pattern=r"^host_[0-9a-f]{32}$")
    source_project_id: str = Field(pattern=r"^project_[0-9a-f]{32}$")
    confirmed: Literal[True]


class SkillToggleRequest(BaseModel):
    """Enable or disable one discovered Skill."""

    enabled: bool


class PluginInstallRequest(BaseModel):
    """Install one local plugin directory from an authorized root."""

    source: str = Field(min_length=1, max_length=2_000)


class MarketplacePluginInstallRequest(BaseModel):
    """Install one exact entry from an authorized Codex marketplace."""

    marketplace_path: str = Field(min_length=1, max_length=2_000)
    plugin_name: str = Field(pattern=r"^[A-Za-z0-9._-]{1,120}$")


class PluginTrustRequest(BaseModel):
    """Bind or remove trust for the plugin's current fingerprint."""

    trusted: bool
    method: Literal["manual", "publisher"] = "manual"


class HookStateRequest(BaseModel):
    """Review or enable one exact hash-bound lifecycle hook definition."""

    trusted: bool | None = None
    enabled: bool | None = None
    project_path: str | None = Field(default=None, min_length=1, max_length=2_000)

    @model_validator(mode="after")
    def require_change(self) -> HookStateRequest:
        if self.trusted is None and self.enabled is None:
            raise ValueError("At least one hook state field is required")
        return self


class ProjectHookLayerTrustRequest(BaseModel):
    """Trust the exact current project .codex Hook configuration layer."""

    project_path: str = Field(min_length=1, max_length=2_000)
    trusted: bool


class HookDebugPreviewRequest(BaseModel):
    """Build one safe synthetic Hook input bound to the selected project."""

    project_path: str = Field(min_length=1, max_length=2_000)
    matcher_value: str = Field(default="", max_length=500)
    sample_input: dict[str, Any] = Field(default_factory=dict)


class HookDebugExecuteRequest(BaseModel):
    """Consume a one-time Hook debug preview after explicit confirmation."""

    project_path: str = Field(min_length=1, max_length=2_000)
    preview_token: str = Field(min_length=20, max_length=200)
    confirmed: Literal[True]


class PluginPublisherRequest(BaseModel):
    """Register one local Ed25519 publisher trust key."""

    label: str = Field(min_length=1, max_length=120)
    public_key: str = Field(min_length=40, max_length=200)


class PluginPublisherRevokeRequest(BaseModel):
    """Explicitly revoke one publisher key and invalidate dependent plugins."""

    confirmed: Literal[True]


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
    execution_owner: str = Field(default="manager", pattern="^(manager|work)$")
    denied_paths: list[str] = Field(default_factory=list, max_length=100)
    read_only_paths: list[str] = Field(default_factory=list, max_length=100)
    allowed_commands: list[list[str]] = Field(default_factory=list, max_length=100)
    denied_commands: list[list[str]] = Field(default_factory=list, max_length=100)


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


class OrgPolicyImportRequest(BaseModel):
    """Import one signed organization policy package; content is never edited."""

    path: str | None = Field(default=None, max_length=2_000)
    envelope: dict[str, Any] | None = None


class OrgPolicyKeyRequest(BaseModel):
    """Bootstrap device trust for one organization signing key."""

    org_id: str = Field(min_length=1, max_length=120)
    public_key: str = Field(min_length=1, max_length=200)
    label: str = Field(default="", max_length=120)


class OrgApprovalResponseRequest(BaseModel):
    """One signed organization approval response envelope."""

    envelope: dict[str, Any]


class DriverInstallRequest(BaseModel):
    """Explicit user action installing one pinned, hash-verified driver package."""

    package_path: str = Field(min_length=1, max_length=2_000)
    sha256: str = Field(min_length=64, max_length=64)
    version: str = Field(min_length=1, max_length=40)
    confirm: bool = False


class InteractionSessionCreateRequest(BaseModel):
    """Create one persisted page session with restricted metadata only."""

    surface: Literal["browser", "computer"]
    driver_id: str = Field(min_length=1, max_length=80)
    origin: str = Field(min_length=1, max_length=500)
    thread_id: str = Field(min_length=1, max_length=200)
    tab_title: str = Field(default="", max_length=200)


class InteractionSessionResumeRequest(BaseModel):
    """Resume one persisted session; the origin must match the binding."""

    origin: str = Field(min_length=1, max_length=500)

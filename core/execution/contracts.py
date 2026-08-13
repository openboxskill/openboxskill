"""Typed per-run execution contracts, grants, and structured tool results."""

from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Literal

from core.execution_intent import analyze_execution_intent
from tools.risk import ToolRisk

ExecutionIntent = Literal["read", "write", "execute", "destructive", "external"]
CollaborationMode = Literal["plan", "build"]

READ_TOOLS = frozenset(
    {
        "list_workspace_files",
        "read_workspace_file",
        "read_web_page",
        "read_tool_output",
        "get_cursor_cloud_usage",
        "get_managed_worktree_status",
        "get_managed_worktree_diff",
        "get_managed_pull_request",
        "get_managed_pull_requests",
        "plan_managed_pull_request_stack",
        "spawn_subagent",
        "send_subagent_message",
        "list_sibling_subagents",
    }
)
WRITE_TOOLS = frozenset(
    {
        "write_workspace_file",
        "stage_managed_worktree_paths",
        "unstage_managed_worktree_paths",
    }
)
EXECUTE_TOOLS = frozenset(
    {
        "run_project_command",
        "delegate_to_codex",
        "delegate_to_factory_droid",
        "delegate_to_kimi_code",
        "commit_managed_worktree",
    }
)
DESTRUCTIVE_TOOLS = frozenset({"delete_workspace_path"})
EXTERNAL_TOOLS = frozenset(
    {
        "call_n8n_webhook",
        "delegate_to_cursor_cloud",
        "push_managed_worktree",
        "create_managed_pull_request",
        "update_managed_pull_request",
        "merge_managed_pull_request",
        "update_managed_pull_request_collaboration",
        "enqueue_managed_pull_request",
        "dequeue_managed_pull_request",
        "update_managed_pull_request_branch",
        "batch_update_managed_pull_request_collaboration",
        "update_managed_pull_request_review_thread",
        "update_managed_pull_request_file_viewed",
        "retry_managed_pull_request_merge_group_failed_jobs",
        "refresh_managed_pull_request_stack",
    }
)
GIT_DELIVERY_TOOLS = frozenset(
    {
        "get_managed_worktree_status",
        "get_managed_worktree_diff",
        "stage_managed_worktree_paths",
        "unstage_managed_worktree_paths",
        "commit_managed_worktree",
        "push_managed_worktree",
        "create_managed_pull_request",
        "get_managed_pull_request",
        "get_managed_pull_requests",
        "update_managed_pull_request",
        "merge_managed_pull_request",
        "update_managed_pull_request_collaboration",
        "enqueue_managed_pull_request",
        "dequeue_managed_pull_request",
        "update_managed_pull_request_branch",
        "batch_update_managed_pull_request_collaboration",
        "plan_managed_pull_request_stack",
        "update_managed_pull_request_review_thread",
        "update_managed_pull_request_file_viewed",
        "retry_managed_pull_request_merge_group_failed_jobs",
        "refresh_managed_pull_request_stack",
    }
)

@dataclass(frozen=True, slots=True)
class ToolGrant:
    """One expiring, run-bound authorization derived from user intent."""

    grant_id: str
    run_id: str
    allowed_tools: tuple[str, ...]
    intents: tuple[ExecutionIntent, ...]
    argument_constraints: dict[str, dict[str, Any]]
    invariants: tuple[str, ...]
    source: str
    issued_at: float
    expires_at: float

    def allows(
        self,
        *,
        run_id: str,
        tool_name: str,
        arguments: dict[str, Any],
        risk: ToolRisk,
        now: float | None = None,
    ) -> tuple[bool, str]:
        """Fail closed on identity, expiry, risk, or argument mismatches."""
        current = time.time() if now is None else now
        if run_id != self.run_id:
            return False, "grant_run_mismatch"
        if current > self.expires_at:
            return False, "grant_expired"
        if tool_name not in self.allowed_tools:
            return False, "tool_not_granted"
        if risk.level not in self.intents:
            return False, "risk_not_granted"
        if risk.external_side_effect and "external" not in self.intents:
            return False, "external_effect_not_granted"
        if "read_only" in self.invariants and risk.level != "read":
            return False, "read_only_invariant"
        constraints = self.argument_constraints.get(tool_name, {})
        required = constraints.get("required_arguments", ())
        if any(name not in arguments for name in required):
            return False, "required_argument_missing"
        exact_paths = constraints.get("exact_paths")
        if exact_paths is not None:
            supplied_path = str(arguments.get("path") or arguments.get("relative_path") or "")
            if supplied_path not in exact_paths:
                return False, "path_not_granted"
        return True, "granted"

    def summary(self) -> dict[str, Any]:
        return {
            "grant_id": self.grant_id,
            "run_id": self.run_id,
            "allowed_tools": list(self.allowed_tools),
            "intents": list(self.intents),
            "invariants": list(self.invariants),
            "source": self.source,
            "expires_at": self.expires_at,
        }


@dataclass(frozen=True, slots=True)
class ExecutionContract:
    """Typed statement of what one autonomous run may attempt and prove."""

    goal: str
    collaboration_mode: CollaborationMode
    intents: tuple[ExecutionIntent, ...]
    allowed_tools: tuple[str, ...]
    argument_constraints: dict[str, dict[str, Any]] = field(default_factory=dict)
    invariants: tuple[str, ...] = ()
    expected_artifacts: tuple[str, ...] = ()
    postconditions: tuple[str, ...] = ()
    verification_commands: tuple[str, ...] = ()
    max_iterations: int = 3

    def issue_grant(self, run_id: str, *, ttl_seconds: int = 900) -> ToolGrant:
        issued_at = time.time()
        canonical = json.dumps(
            {
                "run_id": run_id,
                "goal": self.goal,
                "intents": self.intents,
                "tools": self.allowed_tools,
                "constraints": self.argument_constraints,
                "invariants": self.invariants,
            },
            ensure_ascii=True,
            sort_keys=True,
            default=str,
        )
        return ToolGrant(
            grant_id=f"grant_{hashlib.sha256(canonical.encode()).hexdigest()[:24]}",
            run_id=run_id,
            allowed_tools=self.allowed_tools,
            intents=self.intents,
            argument_constraints=self.argument_constraints,
            invariants=self.invariants,
            source="user_intent_policy_v1",
            issued_at=issued_at,
            expires_at=issued_at + ttl_seconds,
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class ToolResult:
    """Compatibility-safe result used by verification and durable receipts."""

    success: bool
    exit_code: int | None = None
    output: Any | None = None
    output_ref: dict[str, Any] | None = None
    changed_paths: list[str] = field(default_factory=list)
    error: str | None = None
    side_effect_id: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def normalize_tool_result(value: Any) -> ToolResult:
    """Adapt legacy returns while honoring explicit failure and exit codes."""
    if isinstance(value, ToolResult):
        return value
    if isinstance(value, dict) and "success" in value:
        exit_code = value.get("exit_code")
        success = bool(value["success"]) and (exit_code in {None, 0})
        return ToolResult(
            success=success,
            exit_code=int(exit_code) if exit_code is not None else None,
            output=value.get("output"),
            output_ref=value.get("output_ref"),
            changed_paths=[str(item) for item in value.get("changed_paths", [])],
            error=str(value["error"]) if value.get("error") else None,
            side_effect_id=(
                str(value["side_effect_id"]) if value.get("side_effect_id") else None
            ),
            metadata=dict(value.get("metadata") or {}),
        )
    if isinstance(value, str):
        match = re.search(r"(?:^|\n)exit_code=(-?\d+)(?:\n|$)", value)
        if match:
            exit_code = int(match.group(1))
            return ToolResult(
                success=exit_code == 0,
                exit_code=exit_code,
                output=value,
                error=None if exit_code == 0 else f"command exited with {exit_code}",
            )
    return ToolResult(success=True, output=value, metadata={"legacy_adapter": True})


def build_execution_contract(
    request: str,
    task_type: str,
    *,
    catalog: set[str] | None = None,
    catalog_risks: dict[str, ToolRisk] | None = None,
    collaboration_mode: CollaborationMode = "build",
) -> ExecutionContract:
    """Derive least privilege from user-authored intent, never planner evidence."""
    normalized = request.casefold()
    pr_collaboration_requested = (
        "pr" in normalized or "pull request" in normalized
    ) and any(
        marker in normalized
        for marker in ("评审人", "reviewer", "标签", "label", "里程碑", "milestone")
    )
    pr_batch_collaboration_requested = pr_collaboration_requested and any(
        marker in normalized for marker in ("批量", "一批", "batch", "多个 pr", "多个 pull request")
    )
    pr_branch_update_requested = (
        "pr" in normalized or "pull request" in normalized
    ) and (
        any(marker in normalized for marker in ("update branch", "update-branch"))
        or (
            "分支" in normalized
            and any(marker in normalized for marker in ("更新", "同步", "rebase"))
        )
    )
    pr_queue_requested = (
        "合并队列" in normalized
        or "merge queue" in normalized
        or "mergequeue" in normalized
    ) and ("pr" in normalized or "pull request" in normalized)
    pr_dequeue_requested = pr_queue_requested and any(
        marker in normalized
        for marker in ("退出", "移出", "移除", "取消", "remove", "dequeue")
    )
    pr_review_thread_requested = (
        "pr" in normalized or "pull request" in normalized
    ) and any(
        marker in normalized
        for marker in ("review thread", "review-thread", "评审讨论", "代码讨论", "解决讨论", "重新打开讨论")
    )
    pr_file_viewed_requested = (
        "pr" in normalized or "pull request" in normalized
    ) and any(
        marker in normalized
        for marker in ("file viewed", "viewed state", "文件已查看", "文件未查看", "标记看过")
    )
    pr_stack_requested = any(
        marker in normalized for marker in ("pr stack", "pull request stack", "stacked pr", "整栈", "堆叠 pr")
    )
    pr_stack_refresh_requested = pr_stack_requested and any(
        marker in normalized for marker in ("更新", "同步", "refresh", "rebase", "merge")
    )
    pr_merge_group_retry_requested = (
        "pr" in normalized or "pull request" in normalized
    ) and any(
        marker in normalized
        for marker in (
            "merge group", "merge-group", "合并组", "重跑失败检查",
            "重试失败检查", "rerun failed", "retry failed",
        )
    )
    signals = analyze_execution_intent(request)
    if collaboration_mode not in {"plan", "build"}:
        raise ValueError("Collaboration mode must be plan or build")
    read_only = signals.read_only or collaboration_mode == "plan"
    intents: set[ExecutionIntent] = {"read"}
    allowed: set[str] = set(READ_TOOLS)
    constraints: dict[str, dict[str, Any]] = {}

    if not read_only and task_type in {"coding", "automation"}:
        if signals.write:
            intents.add("write")
            allowed.add("write_workspace_file")
            if "unstage" in normalized or "取消暂存" in normalized:
                allowed.add("unstage_managed_worktree_paths")
            elif "stage" in normalized or "暂存" in normalized:
                allowed.add("stage_managed_worktree_paths")
        if signals.execute:
            intents.add("execute")
            allowed.add("run_project_command")
            if "commit" in normalized or "提交" in normalized:
                allowed.add("commit_managed_worktree")
            if "push" in normalized or "推送" in normalized:
                allowed.add("push_managed_worktree")
            if (
                "pull request" in normalized
                or "创建 pr" in normalized
                or "提交 pr" in normalized
            ):
                allowed.add("create_managed_pull_request")
            if "更新 pr" in normalized or "update pr" in normalized:
                allowed.add(
                    "update_managed_pull_request_branch"
                    if pr_branch_update_requested else "update_managed_pull_request"
                )
            if "合并 pr" in normalized or "merge pr" in normalized:
                allowed.add("merge_managed_pull_request")
            if pr_collaboration_requested:
                allowed.add(
                    "batch_update_managed_pull_request_collaboration"
                    if pr_batch_collaboration_requested
                    else "update_managed_pull_request_collaboration"
                )
            if pr_queue_requested:
                allowed.add(
                    "dequeue_managed_pull_request"
                    if pr_dequeue_requested else "enqueue_managed_pull_request"
                )
            if pr_review_thread_requested:
                allowed.add("update_managed_pull_request_review_thread")
            if pr_file_viewed_requested:
                allowed.add("update_managed_pull_request_file_viewed")
            if pr_stack_refresh_requested:
                allowed.add("refresh_managed_pull_request_stack")
            if pr_merge_group_retry_requested:
                allowed.add("retry_managed_pull_request_merge_group_failed_jobs")
        if ("更新 pr" in normalized or "update pr" in normalized) and not pr_branch_update_requested:
            intents.update({"execute", "external"})
            allowed.add("update_managed_pull_request")
        if pr_branch_update_requested:
            intents.update({"execute", "external"})
            allowed.add("update_managed_pull_request_branch")
        if "合并 pr" in normalized or "merge pr" in normalized:
            intents.update({"execute", "external"})
            allowed.add("merge_managed_pull_request")
        if pr_collaboration_requested:
            intents.update({"execute", "external"})
            allowed.add(
                "batch_update_managed_pull_request_collaboration"
                if pr_batch_collaboration_requested
                else "update_managed_pull_request_collaboration"
            )
        if pr_queue_requested:
            intents.update({"execute", "external"})
            allowed.add(
                "dequeue_managed_pull_request"
                if pr_dequeue_requested else "enqueue_managed_pull_request"
            )
        if pr_review_thread_requested:
            intents.update({"execute", "external"})
            allowed.add("update_managed_pull_request_review_thread")
        if pr_file_viewed_requested:
            intents.update({"execute", "external"})
            allowed.add("update_managed_pull_request_file_viewed")
        if pr_stack_refresh_requested:
            intents.update({"execute", "external"})
            allowed.add("refresh_managed_pull_request_stack")
        if pr_merge_group_retry_requested:
            intents.update({"execute", "external"})
            allowed.add("retry_managed_pull_request_merge_group_failed_jobs")
        for tool_name in signals.delegation_tools:
            intents.add("execute")
            allowed.add(tool_name)
        if signals.destructive:
            intents.add("destructive")
            allowed.update(DESTRUCTIVE_TOOLS)
            target = _extract_delete_target(request)
            if target:
                constraints["delete_workspace_path"] = {
                    "required_arguments": ["path"],
                    "exact_paths": [target],
                }
        if signals.external:
            intents.add("external")
            if "n8n" in normalized or "webhook" in normalized:
                allowed.add("call_n8n_webhook")
            if "cursor" in normalized:
                allowed.add("delegate_to_cursor_cloud")

    if catalog is not None:
        allowed.intersection_update(catalog)
    if catalog_risks is not None:
        for tool_name, risk in catalog_risks.items():
            if tool_name in GIT_DELIVERY_TOOLS and tool_name not in allowed:
                continue
            if risk.level not in intents:
                continue
            if risk.external_side_effect and "external" not in intents:
                continue
            allowed.add(tool_name)
    invariants = ("read_only",) if read_only else ()
    verification = (
        ("python -m pytest -q",)
        if "测试" in normalized or "验证" in normalized
        else ()
    )
    return ExecutionContract(
        goal=request,
        collaboration_mode=collaboration_mode,
        intents=tuple(sorted(intents)),
        allowed_tools=tuple(sorted(allowed)),
        argument_constraints=constraints,
        invariants=invariants,
        expected_artifacts=(),
        postconditions=(),
        verification_commands=verification,
        max_iterations=3,
    )


def _extract_delete_target(request: str) -> str | None:
    quoted = re.search(r"[`'\"]([^`'\"]+)[`'\"]", request)
    if quoted:
        return quoted.group(1).strip()
    path = re.search(r"(?i)(?:删除|移除)\s+([.\w/\\-]+)", request)
    return path.group(1).strip() if path else None

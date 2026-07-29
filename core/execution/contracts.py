"""Typed per-run execution contracts, grants, and structured tool results."""

from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Literal

from tools.risk import ToolRisk

ExecutionIntent = Literal["read", "write", "execute", "destructive", "external"]

READ_TOOLS = frozenset(
    {
        "list_workspace_files",
        "read_workspace_file",
        "read_web_page",
        "read_tool_output",
        "get_cursor_cloud_usage",
    }
)
WRITE_TOOLS = frozenset({"write_workspace_file"})
EXECUTE_TOOLS = frozenset(
    {
        "run_project_command",
        "delegate_to_codex",
        "delegate_to_factory_droid",
        "delegate_to_kimi_code",
    }
)
DESTRUCTIVE_TOOLS = frozenset({"delete_workspace_path"})
EXTERNAL_TOOLS = frozenset({"call_n8n_webhook", "delegate_to_cursor_cloud"})

_READ_ONLY_MARKERS = (
    "只读",
    "只读取",
    "只分析",
    "不要修改",
    "无需修改",
    "不修改",
    "不要执行",
    "无需执行",
    "不执行",
    "不要删除",
)
_WRITE_MARKERS = (
    "修改",
    "再改",
    "创建",
    "增加",
    "新增",
    "写入",
    "更新",
    "修复",
    "实现",
    "保存",
)
_EXECUTE_MARKERS = ("执行", "运行", "测试", "验证", "构建", "安装", "编译")
_DELETE_MARKERS = ("删除", "移除", "清理掉")
_EXTERNAL_MARKERS = ("n8n", "webhook", "cursor cloud", "云端", "部署", "发布")
_DELEGATION_MARKERS = {
    "codex": "delegate_to_codex",
    "factory": "delegate_to_factory_droid",
    "droid": "delegate_to_factory_droid",
    "kimi": "delegate_to_kimi_code",
}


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
) -> ExecutionContract:
    """Derive least privilege from user-authored intent, never planner evidence."""
    normalized = request.casefold()
    read_only = any(marker in normalized for marker in _READ_ONLY_MARKERS)
    intents: set[ExecutionIntent] = {"read"}
    allowed: set[str] = set(READ_TOOLS)
    constraints: dict[str, dict[str, Any]] = {}

    if not read_only and task_type in {"coding", "automation"}:
        if any(marker in normalized for marker in _WRITE_MARKERS):
            intents.add("write")
            allowed.update(WRITE_TOOLS)
        if any(marker in normalized for marker in _EXECUTE_MARKERS):
            intents.add("execute")
            allowed.add("run_project_command")
        for marker, tool_name in _DELEGATION_MARKERS.items():
            if marker in normalized:
                intents.add("execute")
                allowed.add(tool_name)
        if any(marker in normalized for marker in _DELETE_MARKERS):
            intents.add("destructive")
            allowed.update(DESTRUCTIVE_TOOLS)
            target = _extract_delete_target(request)
            if target:
                constraints["delete_workspace_path"] = {
                    "required_arguments": ["path"],
                    "exact_paths": [target],
                }
        if any(marker in normalized for marker in _EXTERNAL_MARKERS):
            intents.add("external")
            if "n8n" in normalized or "webhook" in normalized:
                allowed.add("call_n8n_webhook")
            if "cursor" in normalized:
                allowed.add("delegate_to_cursor_cloud")

    if catalog is not None:
        allowed.intersection_update(catalog)
    if catalog_risks is not None:
        for tool_name, risk in catalog_risks.items():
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

"""Shared Agent runtime built on LangChain chat models."""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from time import monotonic, time
from typing import Any, Protocol
from uuid import uuid4

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage, ToolMessage
from langchain_core.tools import BaseTool
from langchain_openai import ChatOpenAI

from capabilities.hooks import HookManager
from capabilities.permission_rules import PermissionDecision, PermissionRuleDenied
from capabilities.task_permissions import (
    EXCEPTION_ELIGIBLE_CODES,
    GlobalPermissionGuard,
    TaskPermissionGuard,
)
from config.settings import Settings
from core.execution import (
    CollaborationMode,
    ExecutionContract,
    build_execution_contract,
    normalize_tool_result,
)
from core.execution.action_ledger import ActionLedger
from core.execution.cancellation import AgentRunCancelled, raise_if_cancelled
from core.execution.tool_output_store import ToolOutputStore
from core.interaction_evidence import InteractionEvidenceStore
from core.model_runtime import cloud_provider_chain, resolve_model_runtime
from core.observability import current_run_context
from core.provider_circuit import ProviderCircuitOpen
from core.safety.approval import (
    ApprovalBroker,
    ApprovalDecision,
    ApprovalRequest,
    make_arguments_preview,
    redact_sensitive_text,
)
from core.safety.trust import redact_data
from tools.interaction import get_interaction_spec
from tools.risk import UNKNOWN_TOOL_RISK, resolve_tool_risk
from usage.manager import UsageManager, extract_token_usage, selection_usage_kwargs

NATURAL_RESPONSE_STYLE = """
表达要求：
- 像一个长期合作、说话自然的中文助理，不要写成客服、咨询报告或说明书。
- 先直接回应用户真正关心的事，不要复述问题，不要用“好的”“当然可以”“以下是”等套话开场。
- 简单问题就简短回答；只有信息确实复杂时才使用小标题或列表，不要固定套用“首先、其次、最后”。
- 使用具体、平实的词，少用“赋能、闭环、抓手、维度、落地、综上所述”等空泛表达。
- 不要在结尾机械地说“希望对你有帮助”“如果需要我可以继续”。
- 可以有明确判断和自然语气，但不要假装拥有未经提供的经历或感受。
- 用户明确要求正式报告、表格、步骤或特定文风时，以用户要求为准。
""".strip()

MAX_TOOL_MESSAGE_CHARACTERS = 30_000
MAX_TOOL_ROUNDS = 16
LONG_TOOL_OUTPUT_TOKENS = 2_000
COMPRESSED_TOOL_OUTPUT_TOKENS = 500
LOCAL_TOOL_OUTPUT_HEAD_TOKENS = 1_200
LOCAL_TOOL_OUTPUT_TAIL_TOKENS = 400
COMPRESSOR_INPUT_TOKENS = 12_000


class AgentResult(dict[str, Any]):
    """JSON-serializable result returned by every Agent."""


class AgentProtocol(Protocol):
    """Contract required by the graph for specialist Agents."""

    name: str

    def run(
        self,
        request: str,
        task_type: str,
        memory_context: list[dict[str, Any]] | None = None,
        recent_context: list[dict[str, str]] | None = None,
        assembled_context: str | None = None,
        attachments: dict[str, Any] | None = None,
        execution_directive: str | None = None,
        progress_callback: Callable[[dict[str, Any]], None] | None = None,
        *,
        run_id: str = "",
        approval_broker: ApprovalBroker | None = None,
        execution_contract: ExecutionContract | None = None,
        collaboration_mode: CollaborationMode = "build",
        task_permissions: dict[str, Any] | None = None,
        task_permission_root_aliases: list[tuple[str, str]] | None = None,
        model_selection: dict[str, Any] | None = None,
    ) -> AgentResult:
        """Execute a user request and return structured output."""

    async def arun(
        self,
        request: str,
        task_type: str,
        memory_context: list[dict[str, Any]] | None = None,
        recent_context: list[dict[str, str]] | None = None,
        assembled_context: str | None = None,
        attachments: dict[str, Any] | None = None,
        execution_directive: str | None = None,
        progress_callback: Callable[[dict[str, Any]], None] | None = None,
        *,
        run_id: str = "",
        approval_broker: ApprovalBroker | None = None,
        execution_contract: ExecutionContract | None = None,
        collaboration_mode: CollaborationMode = "build",
        task_permissions: dict[str, Any] | None = None,
        task_permission_root_aliases: list[tuple[str, str]] | None = None,
        model_selection: dict[str, Any] | None = None,
    ) -> AgentResult:
        """Execute a user request without blocking the caller's event loop."""


def extract_text_content(content: Any) -> str:
    """Extract user-facing text while discarding provider reasoning blocks."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
                continue
            if not isinstance(block, dict):
                continue
            if block.get("type") not in {"text", "output_text"}:
                continue
            value = block.get("text") or block.get("content")
            if isinstance(value, str):
                parts.append(value)
        return "\n".join(parts).strip()
    return str(content)


@dataclass(slots=True)
class BaseAgent:
    """Base implementation with OpenAI and deterministic local fallback modes."""

    name: str
    role: str
    system_prompt: str
    model: BaseChatModel | None = None
    model_provider: str = "local"
    model_fallbacks: list[tuple[str, BaseChatModel]] = field(default_factory=list)
    fast_model: BaseChatModel | None = None
    tools: list[BaseTool] = field(default_factory=list)
    usage: UsageManager | None = None
    tool_output_store: ToolOutputStore | None = None
    action_ledger: ActionLedger | None = None
    interaction_evidence: InteractionEvidenceStore | None = None
    permission_workspace: Path | None = None
    permission_roots: list[Path] = field(default_factory=list)
    global_permission_policy: dict[str, Any] = field(default_factory=dict)
    hook_manager: HookManager | None = None
    hook_cwd: Path | None = None

    def run(
        self,
        request: str,
        task_type: str,
        memory_context: list[dict[str, Any]] | None = None,
        recent_context: list[dict[str, str]] | None = None,
        assembled_context: str | None = None,
        attachments: dict[str, Any] | None = None,
        execution_directive: str | None = None,
        progress_callback: Callable[[dict[str, Any]], None] | None = None,
        *,
        run_id: str = "",
        approval_broker: ApprovalBroker | None = None,
        execution_contract: ExecutionContract | None = None,
        collaboration_mode: CollaborationMode = "build",
        task_permissions: dict[str, Any] | None = None,
        task_permission_root_aliases: list[tuple[str, str]] | None = None,
        model_selection: dict[str, Any] | None = None,
    ) -> AgentResult:
        """Compatibility wrapper for synchronous CLI and graph callers."""
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            pass
        else:
            raise RuntimeError(
                "BaseAgent.run() cannot be called from a running event loop; "
                "use 'await agent.arun(...)' instead."
            )
        return asyncio.run(
            self.arun(
                request,
                task_type,
                memory_context,
                recent_context,
                assembled_context,
                attachments,
                execution_directive,
                progress_callback,
                run_id=run_id,
                approval_broker=approval_broker,
                execution_contract=execution_contract,
                collaboration_mode=collaboration_mode,
                task_permissions=task_permissions,
                task_permission_root_aliases=task_permission_root_aliases,
                model_selection=model_selection,
            )
        )

    async def arun(
        self,
        request: str,
        task_type: str,
        memory_context: list[dict[str, Any]] | None = None,
        recent_context: list[dict[str, str]] | None = None,
        assembled_context: str | None = None,
        attachments: dict[str, Any] | None = None,
        execution_directive: str | None = None,
        progress_callback: Callable[[dict[str, Any]], None] | None = None,
        *,
        run_id: str = "",
        approval_broker: ApprovalBroker | None = None,
        execution_contract: ExecutionContract | None = None,
        collaboration_mode: CollaborationMode = "build",
        task_permissions: dict[str, Any] | None = None,
        task_permission_root_aliases: list[tuple[str, str]] | None = None,
        model_selection: dict[str, Any] | None = None,
    ) -> AgentResult:
        """Run through an async model path, or create a local fallback plan."""
        effective_run_id = run_id or uuid4().hex
        memory_context = memory_context or []
        recent_context = recent_context or []
        attachments = attachments or {}
        recalled_text = "\n".join(
            f"- {item.get('text', '')}" for item in memory_context if item.get("text")
        )
        recent_text = "\n".join(
            f"{item['role']}: {item['content']}" for item in recent_context
        )
        context_text = assembled_context or (
            f"近期对话：\n{recent_text or '无'}\n"
            f"长期记忆：\n{recalled_text or '无'}"
        )
        tool_trace: list[dict[str, Any]] = []
        approval_cache: dict[str, tuple[str, ApprovalDecision]] = {}
        selected_model = (
            self.fast_model
            if (model_selection or {}).get("tier") == "fast" and self.fast_model is not None
            else self.model
        )
        if selected_model is not None:
            contract_request = request
            if request.strip().casefold() in {
                "继续",
                "继续做",
                "你来做",
                "你来做啊",
                "开始吧",
                "那就做",
                "接着做",
            }:
                prior_user_request = next(
                    (
                        item.get("content", "")
                        for item in reversed(recent_context)
                        if item.get("role") == "user" and item.get("content")
                    ),
                    "",
                )
                if prior_user_request:
                    contract_request = f"{prior_user_request}\n用户继续确认：{request}"
            catalog_by_name = {tool.name: tool for tool in self.tools}
            catalog_risks = {
                name: resolve_tool_risk(tool, {})
                for name, tool in catalog_by_name.items()
            }
            contract = execution_contract or build_execution_contract(
                contract_request,
                task_type,
                catalog=set(catalog_by_name),
                catalog_risks=catalog_risks,
                collaboration_mode=collaboration_mode,
            )
            task_guard = (
                TaskPermissionGuard(
                    self.permission_workspace,
                    self.permission_roots,
                    task_permissions,
                    root_aliases=task_permission_root_aliases,
                )
                if self.permission_workspace is not None and self.permission_roots
                else None
            )
            if task_guard is not None:
                contract = replace(
                    contract,
                    allowed_tools=task_guard.restrict_tool_names(
                        contract.allowed_tools
                    ),
                    invariants=(
                        *contract.invariants,
                        f"task_permissions:{task_guard.policy['revision']}",
                    ),
                )
            global_guard = (
                GlobalPermissionGuard(
                    self.permission_workspace,
                    self.permission_roots,
                    self.global_permission_policy,
                )
                if self.permission_workspace is not None
                and (
                    self.permission_roots
                    or self.global_permission_policy.get("rules_status")
                    == "invalid_blocked"
                    or self.global_permission_policy.get("admin_policy", {}).get(
                        "roots_restricted", False
                    )
                )
                else None
            )
            grant = contract.issue_grant(effective_run_id)
            bound_tools = [
                tool for tool in self.tools if tool.name in grant.allowed_tools
            ]
            prompt_text = (
                f"任务类型：{task_type}\n"
                f"用户需求：{request}\n"
                f"Context Engine 组装的上下文：\n{context_text}\n"
                f"文档附件内容：\n{attachments.get('text', '') or '无'}\n"
                f"本轮执行要求：\n{execution_directive or '按目标自主完成；需要动手时直接调用工具。'}\n"
                f"协作模式：{collaboration_mode}。"
                "请直接回应需求。结构和篇幅由内容决定。"
            )
            image_blocks = [
                {
                    "type": "image_url",
                    "image_url": {"url": image["url"]},
                }
                for image in attachments.get("images", [])
            ]
            human_content: Any = (
                [{"type": "text", "text": prompt_text}, *image_blocks]
                if image_blocks
                else prompt_text
            )
            messages = [
                SystemMessage(
                    content=(
                        f"{self.system_prompt}\n\n{NATURAL_RESPONSE_STYLE}\n\n"
                        "你可以使用系统实际提供的工具。需要读取链接或调用已配置服务时，"
                        "直接调用对应工具；不要笼统声称自己没有网络或外部调用能力。\n"
                        f"本轮执行契约：{json.dumps(contract.to_dict(), ensure_ascii=False)}"
                    )
                ),
                HumanMessage(content=human_content),
            ]
            runnable = (
                selected_model.bind_tools(bound_tools)
                if bound_tools and hasattr(selected_model, "bind_tools")
                else selected_model
            )
            fallback_runnables = [
                (
                    provider,
                    fallback.bind_tools(bound_tools)
                    if bound_tools and hasattr(fallback, "bind_tools")
                    else fallback,
                )
                for provider, fallback in self.model_fallbacks
            ]
            response = await self._ainvoke_model(
                runnable,
                messages,
                fallback_runnables=fallback_runnables,
                model_selection=model_selection,
            )
            actual_provider = response.response_metadata.get(
                "bigbox_provider", self.model_provider
            )
            model_fallback = response.response_metadata.get("bigbox_fallback")
            if actual_provider != self.model_provider:
                for index, (provider, candidate) in enumerate(fallback_runnables):
                    if provider == actual_provider:
                        runnable = candidate
                        fallback_runnables = fallback_runnables[index + 1 :]
                        break
            for _ in range(MAX_TOOL_ROUNDS):
                tool_calls = getattr(response, "tool_calls", None) or []
                if not tool_calls:
                    break
                messages.append(response)
                for call in tool_calls:
                    raise_if_cancelled()
                    tool = catalog_by_name.get(call["name"])
                    arguments = call.get("args") or {}
                    hook_context = ""
                    if self.hook_manager is not None:
                        hook_payload = self._hook_payload(
                            "PreToolUse",
                            effective_run_id,
                            collaboration_mode,
                            tool_name=call["name"],
                            tool_use_id=str(call.get("id") or ""),
                            tool_input=arguments,
                        )
                        hook_runs = await self.hook_manager.run(
                            "PreToolUse",
                            hook_payload,
                            cwd=self._hook_working_directory(),
                            matcher_value=call["name"],
                            session_id=self._hook_session_id(),
                        )
                        hook_decision, hook_input, _hook_reason, hook_context = (
                            self.hook_manager.pre_tool_decision(hook_runs, arguments)
                        )
                        if hook_decision == "rewrite":
                            if not isinstance(hook_input, dict):
                                hook_decision = "deny"
                            else:
                                arguments = hook_input
                    risk_arguments = (
                        dict(arguments)
                        if isinstance(arguments, dict)
                        else {"arguments": arguments}
                    )
                    risk = (
                        resolve_tool_risk(tool, risk_arguments)
                        if tool is not None
                        else UNKNOWN_TOOL_RISK
                    )
                    interaction_spec = get_interaction_spec(tool)
                    observation_before: dict[str, Any] | None = None
                    stable_tool_call_id = self._stable_tool_call_id(
                        effective_run_id,
                        call,
                        risk_arguments,
                    )
                    started = monotonic()
                    success = False
                    self._emit_progress(
                        progress_callback,
                        {
                            "type": "tool_started",
                            "tool": call["name"],
                            "arguments": list((call.get("args") or {}).keys()),
                        },
                    )
                    approval_id: str | None = None
                    approval: str = "not_required"
                    ledger_record: dict[str, Any] | None = None
                    ledger_started = False
                    tool_executed = False
                    deduplicated = False
                    permission_decision: dict[str, Any] | None = None
                    permission_events: list[dict[str, Any]] = []
                    permission_exception: dict[str, Any] | None = None
                    global_prechecked = False
                    granted, policy_decision = grant.allows(
                        run_id=effective_run_id,
                        tool_name=call["name"],
                        arguments=risk_arguments,
                        risk=risk,
                    )
                    if self.hook_manager is not None and hook_decision == "deny":
                        granted = False
                        policy_decision = "hook_pre_tool_denied"
                    if granted and task_guard is not None:
                        try:
                            task_guard.check_tool(call["name"], risk_arguments)
                        except PermissionRuleDenied as exc:
                            policy_decision = exc.decision.code
                            permission_decision = exc.decision.to_dict()
                            permission_events.append(
                                self._permission_event(
                                    effective_run_id,
                                    stable_tool_call_id,
                                    call["name"],
                                    exc.decision,
                                    len(permission_events),
                                )
                            )
                            self._emit_progress(
                                progress_callback,
                                {
                                    "type": "permission_decision",
                                    **permission_decision,
                                    "tool": call["name"],
                                },
                            )
                            eligible = (
                                exc.decision.scope == "task"
                                and exc.decision.code in EXCEPTION_ELIGIBLE_CODES
                            )
                            if eligible:
                                try:
                                    task_guard.check_tool(
                                        call["name"],
                                        risk_arguments,
                                        exception=exc.decision,
                                    )
                                    if global_guard is not None:
                                        global_guard.check_tool(
                                            call["name"],
                                            risk_arguments,
                                        )
                                        global_prechecked = True
                                except PermissionRuleDenied as deeper:
                                    granted = False
                                    policy_decision = deeper.decision.code
                                    permission_decision = deeper.decision.to_dict()
                                    permission_events.append(
                                        self._permission_event(
                                            effective_run_id,
                                            stable_tool_call_id,
                                            call["name"],
                                            deeper.decision,
                                            len(permission_events),
                                        )
                                    )
                                    self._emit_progress(
                                        progress_callback,
                                        {
                                            "type": "permission_decision",
                                            **permission_decision,
                                            "tool": call["name"],
                                        },
                                    )
                                else:
                                    approval_id, decision = await self._request_approval_async(
                                        effective_run_id,
                                        stable_tool_call_id,
                                        call["name"],
                                        risk.level,
                                        (
                                            f"当前任务规则拦截了这次调用（{risk.summary}）；"
                                            "批准只允许"
                                            "这一组精确参数一次，不会修改权限配置。"
                                        ),
                                        risk_arguments,
                                        approval_broker,
                                        progress_callback,
                                        kind="permission_exception",
                                    )
                                    approval = decision
                                    outcome = f"exception_{decision}"
                                    permission_events[-1]["outcome"] = outcome
                                    permission_exception = {
                                        "outcome": outcome,
                                        "approval_id": approval_id,
                                        "decision_code": exc.decision.code,
                                        "rule_sha256": exc.decision.rule_sha256,
                                    }
                                    self._emit_progress(
                                        progress_callback,
                                        {
                                            "type": "approval_resolved",
                                            "kind": "permission_exception",
                                            "approval_id": approval_id,
                                            "run_id": effective_run_id,
                                            "tool_call_id": stable_tool_call_id,
                                            "tool": call["name"],
                                            "decision": decision,
                                        },
                                    )
                                    granted = decision == "approved"
                                    policy_decision = (
                                        "permission_exception_approved"
                                        if granted
                                        else exc.decision.code
                                    )
                            else:
                                granted = False
                    if granted and global_guard is not None and not global_prechecked:
                        try:
                            global_guard.check_tool(call["name"], risk_arguments)
                        except PermissionRuleDenied as exc:
                            granted = False
                            policy_decision = exc.decision.code
                            permission_decision = exc.decision.to_dict()
                            permission_events.append(
                                self._permission_event(
                                    effective_run_id,
                                    stable_tool_call_id,
                                    call["name"],
                                    exc.decision,
                                    len(permission_events),
                                )
                            )
                            self._emit_progress(
                                progress_callback,
                                {
                                    "type": "permission_decision",
                                    **permission_decision,
                                    "tool": call["name"],
                                },
                            )
                    if granted and interaction_spec and interaction_spec.kind == "act":
                        if self.interaction_evidence is None:
                            granted = False
                            policy_decision = "interaction_evidence_unavailable"
                        else:
                            observation_before = self.interaction_evidence.latest_observation(
                                effective_run_id,
                                interaction_spec.surface,
                            )
                            if observation_before is None:
                                granted = False
                                policy_decision = "interaction_observation_required"
                    if not granted:
                        result: object = {
                            "success": False,
                            "error": f"Tool blocked by execution grant: {policy_decision}",
                            "metadata": {"policy_decision": policy_decision},
                        }
                    elif (
                        self.action_ledger is not None
                        and risk.level != "read"
                        and tool is not None
                    ):
                        ledger_record = self.action_ledger.prepare(
                            run_id=effective_run_id,
                            tool_call_id=stable_tool_call_id,
                            tool_name=call["name"],
                            arguments=risk_arguments,
                            risk_level=risk.level,
                            effect_type=(
                                "external" if risk.external_side_effect else risk.level
                            ),
                            grant=grant.summary(),
                        )
                        ledger_status = ledger_record.get("status")
                        if ledger_status == "succeeded":
                            result = ledger_record.get("result") or {
                                "success": True,
                                "metadata": {"deduplicated": True},
                            }
                            deduplicated = True
                            success = True
                            policy_decision = "deduplicated_succeeded"
                        elif ledger_status in {"started", "failed", "unknown"}:
                            granted = False
                            policy_decision = f"ledger_{ledger_status}"
                            result = {
                                "success": False,
                                "error": (
                                    "Tool blocked by action ledger: "
                                    f"{ledger_status}; automatic replay is unsafe"
                                ),
                            }
                        elif risk.approval == "never":
                            self.action_ledger.set_approval(
                                ledger_record["action_id"],
                                "not_required",
                            )
                        elif approval != "not_required":
                            self.action_ledger.set_approval(
                                ledger_record["action_id"],
                                approval,
                            )
                    if (
                        granted
                        and not deduplicated
                        and risk.approval != "never"
                        and approval == "not_required"
                    ):
                        hook_approval = "defer"
                        if self.hook_manager is not None:
                            permission_runs = await self.hook_manager.run(
                                "PermissionRequest",
                                self._hook_payload(
                                    "PermissionRequest",
                                    effective_run_id,
                                    collaboration_mode,
                                    tool_name=call["name"],
                                    tool_input={
                                        **risk_arguments,
                                        "description": risk.summary,
                                    },
                                ),
                                cwd=self._hook_working_directory(),
                                matcher_value=call["name"],
                                session_id=self._hook_session_id(),
                            )
                            hook_approval, _hook_approval_reason = (
                                self.hook_manager.permission_decision(permission_runs)
                            )
                        if hook_approval == "allow":
                            approval = "approved"
                            approval_id = "hook_" + stable_tool_call_id[:24]
                        elif hook_approval == "deny":
                            approval = "denied"
                            approval_id = "hook_" + stable_tool_call_id[:24]
                            policy_decision = "hook_permission_denied"
                        else:
                            cached = approval_cache.get(stable_tool_call_id)
                            if cached is None:
                                approval_id, decision = await self._request_approval_async(
                                    effective_run_id,
                                    stable_tool_call_id,
                                    call["name"],
                                    risk.level,
                                    risk.summary,
                                    risk_arguments,
                                    approval_broker,
                                    progress_callback,
                                )
                                approval_cache[stable_tool_call_id] = (
                                    approval_id,
                                    decision,
                                )
                            else:
                                approval_id, decision = cached
                            approval = decision
                        if self.action_ledger is not None and ledger_record:
                            self.action_ledger.set_approval(
                                ledger_record["action_id"],
                                approval,
                            )
                        self._emit_progress(
                            progress_callback,
                            {
                                "type": "approval_resolved",
                                "approval_id": approval_id,
                                "run_id": effective_run_id,
                                "tool_call_id": stable_tool_call_id,
                                "tool": call["name"],
                                "decision": approval,
                            },
                        )
                    if not granted or deduplicated:
                        pass
                    elif approval not in {"not_required", "approved"}:
                        result = {
                            "success": False,
                            "error": f"Tool blocked by approval gate: {approval}",
                        }
                    elif tool is None:
                        result = {
                            "success": False,
                            "error": f"Unknown tool: {call['name']}",
                        }
                    else:
                        try:
                            if self.action_ledger is not None and ledger_record:
                                ledger_started = self.action_ledger.start(
                                    ledger_record["action_id"]
                                )
                                if not ledger_started:
                                    raise RuntimeError(
                                        "action ledger refused duplicate start"
                                    )
                            tool_executed = True
                            result = await self._execute_tool_call_async(
                                tool,
                                arguments,
                            )
                            structured_result = normalize_tool_result(result)
                            success = structured_result.success
                            result = structured_result.to_dict()
                            self._record_tool_usage(
                                call["name"],
                                structured_result.success,
                                started,
                                result,
                            )
                        except PermissionRuleDenied as exc:
                            policy_decision = exc.decision.code
                            permission_decision = exc.decision.to_dict()
                            permission_events.append(
                                self._permission_event(
                                    effective_run_id,
                                    stable_tool_call_id,
                                    call["name"],
                                    exc.decision,
                                    len(permission_events),
                                )
                            )
                            self._emit_progress(
                                progress_callback,
                                {
                                    "type": "permission_decision",
                                    **permission_decision,
                                    "tool": call["name"],
                                },
                            )
                            self._record_tool_usage(call["name"], False, started)
                            result = {
                                "success": False,
                                "error": f"Tool blocked by permission rule: {exc}",
                                "metadata": {
                                    "policy_decision": policy_decision,
                                    "permission_decision": permission_decision,
                                },
                            }
                        except Exception as exc:  # noqa: BLE001 - tool boundary
                            self._record_tool_usage(
                                call["name"],
                                False,
                                started,
                            )
                            result = {
                                "success": False,
                                "error": f"Tool failed: {type(exc).__name__}: {exc}",
                            }
                    structured_result = normalize_tool_result(result)
                    success = success and structured_result.success
                    if self.action_ledger is not None and ledger_record:
                        action_id = ledger_record["action_id"]
                        if ledger_started and structured_result.success:
                            self.action_ledger.succeed(
                                action_id,
                                structured_result.to_dict(),
                            )
                        elif not deduplicated and (
                            ledger_started
                            or approval not in {"not_required", "approved"}
                        ):
                            self.action_ledger.fail(
                                action_id,
                                structured_result.error or "action failed",
                                structured_result.to_dict(),
                            )
                    interaction_record = None
                    if interaction_spec and self.interaction_evidence is not None:
                        interaction_record = self.interaction_evidence.record(
                            run_id=effective_run_id,
                            tool_call_id=stable_tool_call_id,
                            tool_name=call["name"],
                            spec=interaction_spec,
                            arguments=risk_arguments,
                            result=structured_result.to_dict(),
                            success=success,
                            approval=approval,
                            action_id=(
                                ledger_record.get("action_id") if ledger_record else None
                            ),
                            observation_id_before=(
                                observation_before.get("evidence_id")
                                if observation_before
                                else None
                            ),
                        )
                        self._emit_progress(
                            progress_callback,
                            {
                                "type": "interaction_evidence",
                                "evidence_id": interaction_record["evidence_id"],
                                "surface": interaction_record["surface"],
                                "kind": interaction_record["kind"],
                                "status": interaction_record["status"],
                            },
                        )
                    safe_result = redact_sensitive_text(
                        json.dumps(
                            redact_data(structured_result.to_dict()),
                            ensure_ascii=False,
                            default=str,
                        )
                    )
                    post_hook_feedback = ""
                    if self.hook_manager is not None and tool_executed:
                        post_runs = await self.hook_manager.run(
                            "PostToolUse",
                            self._hook_payload(
                                "PostToolUse",
                                effective_run_id,
                                collaboration_mode,
                                tool_name=call["name"],
                                tool_use_id=str(call.get("id") or stable_tool_call_id),
                                tool_input=risk_arguments,
                                tool_response=redact_data(structured_result.to_dict()),
                            ),
                            cwd=self._hook_working_directory(),
                            matcher_value=call["name"],
                            session_id=self._hook_session_id(),
                        )
                        post_blocked, post_reason, post_context = (
                            self.hook_manager.post_tool_feedback(post_runs)
                        )
                        if post_blocked:
                            post_hook_feedback = post_reason or "Tool result blocked by hook"
                        elif post_context:
                            post_hook_feedback = post_context
                    if hook_context:
                        safe_result += "\nLifecycle hook context: " + hook_context
                    if post_hook_feedback:
                        safe_result = "Lifecycle hook feedback: " + post_hook_feedback
                    tool_content, output_ref = await self._prepare_tool_content(
                        effective_run_id,
                        call["name"],
                        safe_result,
                        progress_callback,
                        model=selected_model,
                        model_selection=model_selection,
                    )
                    trace_item = {
                        "name": call["name"],
                        "success": success,
                        "duration_ms": int((monotonic() - started) * 1000),
                        "summary": tool_content[:1000],
                        "approval_id": approval_id,
                        "approval": approval,
                        "risk_level": risk.level,
                        "policy_decision": policy_decision,
                        "permission_decision": permission_decision,
                        "permission_events": permission_events,
                        "permission_exception": permission_exception,
                        "exit_code": structured_result.exit_code,
                        "changed_paths": structured_result.changed_paths,
                        "error": structured_result.error,
                        "side_effect_id": structured_result.side_effect_id,
                        "action_id": (
                            ledger_record.get("action_id") if ledger_record else None
                        ),
                        "idempotency_key": (
                            ledger_record.get("idempotency_key")
                            if ledger_record
                            else None
                        ),
                        "interaction_evidence_id": (
                            interaction_record.get("evidence_id")
                            if interaction_record
                            else None
                        ),
                        "observation_id_before": (
                            interaction_record.get("observation_id_before")
                            if interaction_record
                            else None
                        ),
                    }
                    if output_ref is not None:
                        trace_item.update(output_ref)
                    if call["name"] == "read_tool_output":
                        trace_item.update(
                            {
                                "reference_id": str(
                                    risk_arguments.get("reference_id", "")
                                )[:100],
                                "offset_tokens": int(
                                    risk_arguments.get("offset_tokens", 0)
                                ),
                                "limit_tokens": int(
                                    risk_arguments.get("limit_tokens", 800)
                                ),
                            }
                        )
                    tool_trace.append(trace_item)
                    self._emit_progress(
                        progress_callback,
                        {
                            "type": "tool_finished",
                            "tool": call["name"],
                            "success": success,
                            "duration_ms": int((monotonic() - started) * 1000),
                            "summary": tool_content[:240],
                            "reference_id": (
                                output_ref.get("reference_id")
                                if output_ref is not None
                                else None
                            ),
                        },
                    )
                    if len(tool_content) > MAX_TOOL_MESSAGE_CHARACTERS:
                        tool_content = (
                            tool_content[:MAX_TOOL_MESSAGE_CHARACTERS]
                            + "\n\n[工具结果过长，已截断；请缩小查询范围后继续。]"
                        )
                    messages.append(
                        ToolMessage(
                            content=tool_content,
                            tool_call_id=str(
                                call.get("id") or stable_tool_call_id
                            ),
                        )
                    )
                response = await self._ainvoke_model(
                    runnable,
                    messages,
                    provider=actual_provider,
                    fallback_runnables=fallback_runnables,
                    model_selection=model_selection,
                )
                actual_provider = response.response_metadata.get(
                    "bigbox_provider", actual_provider
                )
                model_fallback = (
                    model_fallback
                    or response.response_metadata.get("bigbox_fallback")
                )
                if response.response_metadata.get("bigbox_fallback"):
                    for index, (provider, candidate) in enumerate(fallback_runnables):
                        if provider == actual_provider:
                            runnable = candidate
                            fallback_runnables = fallback_runnables[index + 1 :]
                            break
            remaining_tool_calls = getattr(response, "tool_calls", None) or []
            if remaining_tool_calls:
                tool_trace.append(
                    {
                        "name": "agent_tool_round_limit",
                        "success": False,
                        "duration_ms": 0,
                        "summary": (
                            f"达到 {MAX_TOOL_ROUNDS} 轮工具调用上限，"
                            f"仍有 {len(remaining_tool_calls)} 个调用等待执行"
                        ),
                    }
                )
            content = extract_text_content(response.content)
            mode = actual_provider
        else:
            content = self._offline_response(request, task_type)
            mode = "local"

        return AgentResult(
            status="success",
            agent=self.name,
            role=self.role,
            task_type=task_type,
            mode=mode,
            request=request,
            run_id=effective_run_id,
            memory_hits=len(memory_context),
            tool_trace=tool_trace,
            execution_contract=(
                contract.to_dict() if selected_model is not None else None
            ),
            model_fallback=(
                model_fallback if selected_model is not None else None
            ),
            model_selection=model_selection,
            result=content,
        )

    async def _prepare_tool_content(
        self,
        run_id: str,
        tool_name: str,
        safe_content: str,
        progress_callback: Callable[[dict[str, Any]], None] | None,
        *,
        model: BaseChatModel | None = None,
        model_selection: dict[str, Any] | None = None,
    ) -> tuple[str, dict[str, Any] | None]:
        """Externalize long output and return a bounded model-facing message."""
        store = self.tool_output_store
        if store is None:
            if len(safe_content) <= MAX_TOOL_MESSAGE_CHARACTERS:
                return safe_content, None
            return (
                safe_content[:MAX_TOOL_MESSAGE_CHARACTERS]
                + "\n\n[工具结果过长，已截断；请缩小查询范围后继续。]",
                None,
            )
        token_count = store.counter.count(safe_content)
        if token_count <= LONG_TOOL_OUTPUT_TOKENS:
            return safe_content, None
        try:
            reference = await asyncio.to_thread(
                store.save,
                run_id,
                tool_name,
                safe_content,
            )
        except Exception as exc:  # noqa: BLE001 - storage failure degrades to a bounded summary
            self._emit_progress(
                progress_callback,
                {
                    "type": "tool_output_store_failed",
                    "tool": tool_name,
                    "error_type": type(exc).__name__,
                },
            )
            return self._local_tool_summary(safe_content), None

        summary = await self._compress_tool_output(
            safe_content,
            model=model,
            model_selection=model_selection,
        )
        self._emit_progress(
            progress_callback,
            {
                "type": "tool_output_externalized",
                "tool": tool_name,
                **reference,
            },
        )
        return (
            (
                f"[完整工具输出：{reference['reference_id']}，"
                f"共 {reference['token_count']} token]\n"
                f"{summary}\n"
                "需要更多原文时调用 read_tool_output 分页读取。"
            ),
            reference,
        )

    async def _compress_tool_output(
        self,
        content: str,
        *,
        model: BaseChatModel | None = None,
        model_selection: dict[str, Any] | None = None,
    ) -> str:
        """Use an online compressor when available, with a deterministic fallback."""
        effective_model = model or self.model
        if effective_model is None:
            return self._local_tool_summary(content)
        counter = self.tool_output_store.counter
        total = counter.count(content)
        if total > COMPRESSOR_INPUT_TOKENS:
            content = (
                counter.slice(content, 0, 9_000)
                + "\n[中间内容已从压缩输入省略]\n"
                + counter.slice(content, total - 3_000, 3_000)
            )
        messages = [
            SystemMessage(
                content=(
                    "把工具输出压缩为不超过 500 token 的事实摘要。保留错误、路径、计数、"
                    "结论和后续操作所需标识；不得补充原文没有的信息。"
                )
            ),
            HumanMessage(content=content),
        ]
        started = monotonic()
        try:
            raise_if_cancelled()
            response = await effective_model.ainvoke(messages)
            raise_if_cancelled()
            summary = extract_text_content(response.content).strip()
            if not summary:
                raise ValueError("compressor returned empty content")
        except AgentRunCancelled:
            raise
        except Exception:  # noqa: BLE001 - local head/tail is the safe fallback
            if self.usage:
                self.usage.record(
                    self.model_provider,
                    "tool_output_compressor",
                    success=False,
                    duration_ms=int((monotonic() - started) * 1000),
                    **selection_usage_kwargs(model_selection),
                )
            return self._local_tool_summary(content)
        metadata = getattr(response, "usage_metadata", None) or {}
        if self.usage:
            self.usage.record(
                self.model_provider,
                "tool_output_compressor",
                success=True,
                duration_ms=int((monotonic() - started) * 1000),
                input_tokens=int(metadata.get("input_tokens", 0)),
                output_tokens=int(metadata.get("output_tokens", 0)),
                **selection_usage_kwargs(model_selection),
            )
        return counter.truncate(summary, COMPRESSED_TOOL_OUTPUT_TOKENS)

    def _local_tool_summary(self, content: str) -> str:
        store = self.tool_output_store
        if store is None:
            return content[:MAX_TOOL_MESSAGE_CHARACTERS]
        counter = store.counter
        total = counter.count(content)
        head = counter.slice(content, 0, LOCAL_TOOL_OUTPUT_HEAD_TOKENS)
        tail_offset = max(LOCAL_TOOL_OUTPUT_HEAD_TOKENS, total - LOCAL_TOOL_OUTPUT_TAIL_TOKENS)
        tail = counter.slice(content, tail_offset, LOCAL_TOOL_OUTPUT_TAIL_TOKENS)
        return f"{head}\n\n[中间工具原文已外置]\n\n{tail}"

    async def _request_approval_async(
        self,
        run_id: str,
        tool_call_id: str,
        tool_name: str,
        risk_level: str,
        summary: str,
        arguments: dict[str, Any],
        broker: ApprovalBroker | None,
        progress_callback: Callable[[dict[str, Any]], None] | None,
        *,
        kind: str = "risk",
    ) -> tuple[str, ApprovalDecision]:
        """Request approval, denying immediately when no broker is available."""
        approval_id = uuid4().hex
        now = time()
        timeout = broker.timeout_seconds if broker is not None else 0.0
        request = ApprovalRequest(
            approval_id=approval_id,
            run_id=run_id,
            tool_call_id=tool_call_id,
            tool_name=tool_name,
            risk_level=risk_level,
            summary=summary,
            arguments_preview=make_arguments_preview(arguments),
            created_at=now,
            expires_at=now + timeout,
            kind=kind,
            thread_id=(
                current_run_context().conversation_thread_id
                if current_run_context() is not None
                else ""
            ),
        )
        if broker is None:
            self._emit_progress(
                progress_callback,
                {
                    "type": "approval_required",
                    **self._approval_request_payload(request),
                    "tool": tool_name,
                    "timeout_seconds": timeout,
                },
            )
            return approval_id, "denied"
        decision = await asyncio.to_thread(
            broker.request,
            request,
            notify=lambda event: self._emit_progress(progress_callback, event),
        )
        if decision in {"denied", "timeout"} and broker.mode != "auto_deny":
            gate = getattr(broker, "org_gate", None)
            if gate is not None:
                escalated = await asyncio.to_thread(
                    gate.escalate,
                    decision=decision,
                    run_id=run_id,
                    tool_call_id=tool_call_id,
                    tool_name=tool_name,
                    risk_level=risk_level,
                    summary=summary,
                    arguments_preview=request.arguments_preview,
                    arguments=arguments,
                    timeout_seconds=timeout,
                )
                if escalated is not None:
                    decision = escalated
        raise_if_cancelled()
        return approval_id, decision

    @staticmethod
    def _permission_event(
        run_id: str,
        tool_call_id: str,
        tool_name: str,
        decision: PermissionDecision,
        index: int,
    ) -> dict[str, Any]:
        """Build one value-free, stable permission-history event."""
        identity = json.dumps(
            {
                "run_id": run_id,
                "tool_call_id": tool_call_id,
                "tool": tool_name,
                "decision": decision.to_dict(),
                "index": index,
            },
            ensure_ascii=True,
            sort_keys=True,
            separators=(",", ":"),
        )
        return {
            "event_id": f"permission_{hashlib.sha256(identity.encode()).hexdigest()[:32]}",
            "run_sha256": hashlib.sha256(run_id.encode()).hexdigest(),
            "occurred_at": time(),
            "tool": tool_name,
            **decision.to_dict(),
            "outcome": "blocked",
        }

    @staticmethod
    def _stable_tool_call_id(
        run_id: str,
        call: dict[str, Any],
        arguments: dict[str, Any],
    ) -> str:
        """Bind provider call identity to canonical arguments for safe reuse."""
        serialized = json.dumps(
            arguments,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        )
        source = (
            f"{run_id}\0{call.get('id', '')}\0{call.get('name', '')}\0{serialized}"
        )
        return hashlib.sha256(source.encode("utf-8")).hexdigest()

    @staticmethod
    def _approval_request_payload(
        request: ApprovalRequest,
    ) -> dict[str, Any]:
        return {
            "approval_id": request.approval_id,
            "run_id": request.run_id,
            "tool_call_id": request.tool_call_id,
            "tool_name": request.tool_name,
            "risk_level": request.risk_level,
            "summary": request.summary,
            "arguments_preview": request.arguments_preview,
            "created_at": request.created_at,
            "expires_at": request.expires_at,
            "kind": request.kind,
        }

    @staticmethod
    def _emit_progress(
        callback: Callable[[dict[str, Any]], None] | None,
        event: dict[str, Any],
    ) -> None:
        if callback is None:
            return
        try:
            callback(event)
        except Exception:  # noqa: BLE001 - progress observers cannot break execution
            return

    async def _ainvoke_model(
        self,
        runnable,
        messages,
        *,
        provider: str | None = None,
        fallback_runnables: list[tuple[str, Any]] | None = None,
        model_selection: dict[str, Any] | None = None,
    ):
        """Invoke a model asynchronously and persist provider token metadata."""
        primary_provider = provider or self.model_provider
        candidates = [(primary_provider, runnable), *(fallback_runnables or [])]
        failed_providers: list[str] = []
        circuit_skipped_providers: list[str] = []
        for index, (candidate_provider, candidate) in enumerate(candidates):
            raise_if_cancelled()
            started = monotonic()
            try:
                if hasattr(candidate, "ainvoke"):
                    response = await candidate.ainvoke(messages)
                else:
                    response = await asyncio.to_thread(candidate.invoke, messages)
            except AgentRunCancelled:
                raise
            except ProviderCircuitOpen:
                if self.usage:
                    self.usage.record(
                        candidate_provider,
                        "model_circuit_skip",
                        success=True,
                        duration_ms=int((monotonic() - started) * 1000),
                        fallback=bool(failed_providers),
                        **selection_usage_kwargs(model_selection),
                    )
                failed_providers.append(candidate_provider)
                circuit_skipped_providers.append(candidate_provider)
                if index == len(candidates) - 1:
                    raise
                continue
            except Exception:
                if self.usage:
                    self.usage.record(
                        candidate_provider,
                        "model",
                        success=False,
                        duration_ms=int((monotonic() - started) * 1000),
                        fallback=bool(failed_providers),
                        **selection_usage_kwargs(model_selection),
                    )
                failed_providers.append(candidate_provider)
                if index == len(candidates) - 1:
                    raise
                continue
            raise_if_cancelled()
            metadata = getattr(response, "usage_metadata", None) or {}
            if self.usage:
                self.usage.record(
                    candidate_provider,
                    "model",
                    success=True,
                    duration_ms=int((monotonic() - started) * 1000),
                    input_tokens=int(metadata.get("input_tokens", 0)),
                    output_tokens=int(metadata.get("output_tokens", 0)),
                    fallback=bool(failed_providers),
                    **selection_usage_kwargs(model_selection),
                )
            response_metadata = getattr(response, "response_metadata", None)
            if not isinstance(response_metadata, dict):
                response_metadata = {}
                response.response_metadata = response_metadata
            response_metadata["bigbox_provider"] = candidate_provider
            if failed_providers:
                response_metadata["bigbox_fallback"] = {
                    "from": failed_providers[0],
                    "to": candidate_provider,
                    "failed_providers": failed_providers,
                    "reason_code": (
                        "provider_circuit_open"
                        if failed_providers[0] in circuit_skipped_providers
                        else "provider_invocation_failed"
                    ),
                }
                if circuit_skipped_providers:
                    response_metadata["bigbox_fallback"]["circuit_skipped_providers"] = (
                        circuit_skipped_providers
                    )
            return response
        raise RuntimeError("No model candidates were available")

    @staticmethod
    def _execute_tool_call_sync(
        tool: BaseTool,
        arguments: dict[str, Any],
    ) -> object:
        """Invoke one synchronous tool; retained for sync-runtime compatibility."""
        return tool.invoke(arguments)

    async def _execute_tool_call_async(
        self,
        tool: BaseTool,
        arguments: dict[str, Any],
    ) -> object:
        """Run a synchronous LangChain tool without blocking the event loop."""
        result = await asyncio.to_thread(
            self._execute_tool_call_sync,
            tool,
            arguments,
        )
        raise_if_cancelled()
        return result

    def _record_tool_usage(
        self,
        name: str,
        success: bool,
        started: float,
        result: object | None = None,
    ) -> None:
        if not self.usage:
            return
        provider = {
            "delegate_to_codex": "codex",
            "delegate_to_factory_droid": "factory",
            "delegate_to_kimi_code": "kimi",
            "delegate_to_cursor_cloud": "cursor",
            "get_cursor_cloud_usage": "cursor",
        }.get(name, "bigbox_tool")
        tokens = extract_token_usage(result)
        self.usage.record(
            provider,
            "tool",
            success=success,
            duration_ms=int((monotonic() - started) * 1000),
            **tokens,
        )

    def _offline_response(self, request: str, task_type: str) -> str:
        """Produce a useful result for local development without an API key."""
        return (
            f"已由{self.role}处理“{request}”。\n"
            f"1. 明确 {task_type} 任务的目标、受众与成功指标。\n"
            "2. 收集现有资源、约束条件与关键风险。\n"
            "3. 拆分为可验证的里程碑，先完成最小可行版本。\n"
            "4. 根据执行反馈持续复盘并调整下一步。"
        )

    @staticmethod
    def _hook_session_id() -> str:
        context = current_run_context()
        return context.conversation_thread_id if context is not None else ""

    def _hook_payload(
        self,
        event: str,
        run_id: str,
        collaboration_mode: CollaborationMode,
        **values: Any,
    ) -> dict[str, Any]:
        context = current_run_context()
        return {
            "session_id": context.conversation_thread_id if context is not None else "",
            "transcript_path": None,
            "cwd": str(self._hook_working_directory()),
            "hook_event_name": event,
            "turn_id": run_id,
            "model": self.model_provider,
            "permission_mode": "plan" if collaboration_mode == "plan" else "default",
            **values,
        }

    def _hook_working_directory(self) -> Path:
        context = current_run_context()
        if context is not None and context.working_directory is not None:
            return context.working_directory
        return self.hook_cwd or self.permission_workspace or Path.cwd()


def create_chat_model(settings: Settings) -> BaseChatModel | None:
    """Create Qwen/OpenAI through LangChain, or return `None` offline."""
    resolution = resolve_model_runtime(settings)
    return _create_provider_model(settings, resolution.effective_provider)


def create_chat_model_candidates(settings: Settings) -> list[tuple[str, BaseChatModel]]:
    """Build the ordered operational fallback chain for the configured mode."""
    return [
        (provider, model)
        for provider in cloud_provider_chain(settings)
        if (model := _create_provider_model(settings, provider)) is not None
    ]


def create_fast_chat_model(settings: Settings) -> BaseChatModel | None:
    """Create the low-latency Qwen model used by eligible turns."""
    resolution = resolve_model_runtime(settings)
    return _create_provider_model(settings, resolution.effective_provider, fast=True)


def _create_provider_model(
    settings: Settings,
    provider: str,
    *,
    fast: bool = False,
) -> BaseChatModel | None:
    if provider == "local":
        return None
    if provider == "qwen":
        return ChatOpenAI(
            api_key=settings.qwen_api_key,
            base_url=settings.qwen_base_url,
            model=settings.qwen_decision_model if fast else settings.qwen_model,
            temperature=settings.qwen_temperature,
            extra_body=(
                {"enable_thinking": False}
                if fast
                else {
                    "enable_thinking": True,
                    "reasoning_effort": settings.qwen_reasoning_effort,
                }
            ),
        )
    return ChatOpenAI(
        api_key=settings.openai_api_key,
        model=settings.openai_model,
        temperature=settings.openai_temperature,
    )

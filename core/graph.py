"""Autonomous LangGraph workflow with planning, execution and verification."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from threading import Event, Lock, Thread
from typing import Any, TypedDict
from uuid import NAMESPACE_URL, uuid4, uuid5

from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from agents import CreativeAgent, KnowledgeAgent, ManagerAgent, WorkAgent
from capabilities.manager import CapabilityManager
from capabilities.org_approvals import OrgApprovalGate
from capabilities.permission_history import project_permission_event
from capabilities.task_permissions import load_task_permission_policy
from config.settings import Settings, get_settings
from context.engine import ContextEngine
from context.session_store import SessionStore
from context.summarizer import SessionSummarizer
from core.agent import (
    AgentProtocol,
    create_chat_model_candidates,
    create_fast_chat_model,
    extract_text_content,
)
from core.execution.action_ledger import ActionLedger
from core.execution.cancellation import (
    AgentRunCancelled,
    bind_cancellation,
    raise_if_cancelled,
    reset_cancellation,
)
from core.execution.checkpoints import CheckpointRuntime
from core.execution.contracts import CollaborationMode
from core.execution.final_response import FinalResponseComposer
from core.execution.goal_audit import GoalCompletionAuditor
from core.execution.outcomes import (
    ExecutionOutcome,
    FinalResponseState,
    execution_outcome_from_result,
    verification_result,
)
from core.execution.tool_output_store import ToolOutputStore
from core.execution.verifier import AdaptiveVerifier
from core.goal_handoff_lifecycle import recover_goal_handoff_imports
from core.goals import GoalStore
from core.interaction_drivers import DriverInstallManager
from core.interaction_evidence import InteractionEvidenceStore
from core.interaction_sessions import InteractionSessionStore
from core.model_routing import TaskModelRouter
from core.model_runtime import resolve_model_runtime
from core.observability import (
    RunContext,
    RunEventEmitter,
    bind_run_context,
    current_run_context,
    reset_run_context,
)
from core.project_guidance import ProjectGuidanceLoader
from core.projects import ProjectCatalog
from core.provider_circuit import (
    ProviderCircuitBreaker,
    protect_model,
    provider_circuit_key,
)
from core.routing import DEFAULT_AGENT_MAP, AdaptiveRouter, AgentRouter
from core.routing.orchestrator import (
    SubtaskState,
    bounded_subtask_result,
    decompose_independent_subtasks,
    synthesize_subtask_results,
)
from core.routing.planner import AdaptivePlanner
from core.safety.approval import ApprovalBroker
from core.safety.approval_store import ApprovalStore
from core.safety.autonomy import build_execution_plan
from core.structured import create_decision_model
from core.subagent_control import SubagentControlRegistry
from core.subagent_runtime import (
    SubagentRuntimeContext,
    bind_subagent_context,
    current_subagent_context,
    reset_subagent_context,
)
from core.subagents import SubagentStore
from core.worktrees import WorktreeManager
from memory.memory import MemoryManager, project_memory_scope
from memory.mempalace import build_memory_manager
from tools.defaults import build_agent_tools, build_workspace_tools
from tools.mcp_bridge import MCPBridge
from tools.registry import ToolRegistry
from tools.risk import ToolRisk
from tools.skill_bridge import build_skill_tools
from usage.manager import UsageManager


def _safe_emit(
    callback: Callable[[dict[str, Any]], None] | None,
    event: dict[str, Any],
) -> None:
    """Emit a progress event without letting observer failures stop the run."""
    if callback is None:
        return
    try:
        callback(event)
    except Exception:  # noqa: BLE001 - progress observers must not stop execution
        return


def _dag_wait_reason(node: dict[str, Any]) -> str:
    """Explain why a DAG-gated subtask must not start yet."""
    blocked_by = (node.get("blocked_reason") or {}).get("blocked_by") or []
    if blocked_by:
        return "被 " + "、".join(
            f"{item['logical_task_id']}({item['status']})" for item in blocked_by
        ) + " 阻塞"
    status = node.get("status")
    if status == "cancelled":
        return "DAG 节点已取消"
    if status == "incomplete":
        return "DAG 节点未完成"
    if status == "paused":
        return "接力导入待用户确认恢复"
    if status == "claimed":
        return "已被其他运行认领"
    return "依赖的子任务尚未完成"


class ActiveSubtaskState(TypedDict):
    """The currently executing subtask and its derived plan."""

    request: str
    task_type: str
    agent: str
    execution_plan: dict[str, Any]


class AgentState(TypedDict, total=False):
    """State shared across all LangGraph nodes."""

    user_input: str
    manager_result: dict[str, Any]
    task_type: str
    selected_agent: str
    route_reason: str
    route_observation: dict[str, Any]
    memory_context: list[dict[str, Any]]
    recent_context: list[dict[str, str]]
    thread_id: str
    incoming_messages: list[dict[str, str]]
    context_stats: dict[str, Any]
    final_result: dict[str, Any]
    execution_outcome: ExecutionOutcome
    execution_metadata: dict[str, Any]
    final_response: FinalResponseState
    attachments: dict[str, Any]
    execution_plan: dict[str, Any]
    iteration: int
    execution_trace: list[dict[str, Any]]
    verification: dict[str, Any]
    project_context: dict[str, Any]
    project_guidance: list[dict[str, Any]]
    goal: dict[str, Any]
    subtasks: list[SubtaskState]
    subtask_index: int
    active_subtask: ActiveSubtaskState
    collaboration_mode: CollaborationMode
    task_permissions: dict[str, Any]
    lifecycle_context: str
    lifecycle_stop_reason: str


@dataclass(slots=True)
class AgentGraph:
    """Runnable Agent workflow plus its configured collaborators."""

    graph: CompiledStateGraph | None
    graph_builder: StateGraph
    memory: MemoryManager
    context_engine: ContextEngine
    capabilities: dict[str, list[str]]
    usage: UsageManager
    approval_broker: ApprovalBroker
    approval_store: ApprovalStore
    checkpoints: CheckpointRuntime
    action_ledger: ActionLedger
    goal_store: GoalStore
    goal_auditor: GoalCompletionAuditor
    subagent_store: SubagentStore
    subagent_controls: SubagentControlRegistry
    worktree_manager: WorktreeManager
    interaction_evidence: InteractionEvidenceStore
    driver_manager: DriverInstallManager
    interaction_sessions: InteractionSessionStore
    provider_circuits: ProviderCircuitBreaker
    provider_circuit_keys: set[str]
    guidance_loader: ProjectGuidanceLoader
    checkpoint_retention_days: int
    checkpoint_keep_runs_per_thread: int
    goal_continuation_delay_seconds: float
    subagent_max_per_run: int
    tool_output_store: ToolOutputStore
    tool_output_retention_days: int
    summarizer: SessionSummarizer
    memory_shutdown_timeout_seconds: float
    permission_workspace: Path
    permission_roots: list[Path]
    permission_policy: dict[str, Any]
    hook_manager: Any
    mcp_bridge: MCPBridge | None = None
    summary_scheduler: Callable[[str], None] | None = None
    checkpoint_maintenance_done: bool = False
    tool_output_maintenance_done: bool = False
    tool_output_maintenance_error: str = ""
    summary_schedule_error: str = ""
    goal_handoff_recovery: dict[str, int] = field(default_factory=dict)
    _sync_loop: asyncio.AbstractEventLoop | None = None
    _sync_thread: Thread | None = None
    _sync_lock: Lock = field(default_factory=Lock)

    def provider_circuit_status(self) -> list[dict[str, Any]]:
        """Return only health state belonging to this runtime generation."""
        return self.provider_circuits.snapshot(circuit_keys=self.provider_circuit_keys)

    async def astart(self) -> None:
        """Start durable collaborators and perform bounded maintenance once."""
        self.memory.start()
        self.goal_handoff_recovery = recover_goal_handoff_imports(self)
        saver = await self.checkpoints.start()
        if self.graph is None:
            self.graph = self.graph_builder.compile(checkpointer=saver)
        if not self.checkpoint_maintenance_done:
            await self.checkpoints.prune(
                self.checkpoint_retention_days,
                self.checkpoint_keep_runs_per_thread,
            )
            self.checkpoint_maintenance_done = True
        if not self.tool_output_maintenance_done:
            try:
                await asyncio.to_thread(
                    self.tool_output_store.prune,
                    self.tool_output_retention_days,
                )
            except Exception as exc:  # noqa: BLE001 - retention cannot block runtime
                self.tool_output_maintenance_error = type(exc).__name__
            self.tool_output_maintenance_done = True

    async def ashutdown(self) -> bool:
        """Close approval, memory, and checkpoint resources."""
        self.approval_broker.shutdown()
        memory_closed = await asyncio.to_thread(
            self.memory.shutdown,
            self.memory_shutdown_timeout_seconds,
        )
        mcp_closed = (
            await asyncio.to_thread(self.mcp_bridge.close)
            if self.mcp_bridge is not None
            else True
        )
        await self.checkpoints.shutdown()
        self.action_ledger.close()
        self.goal_store.close()
        self.subagent_store.close()
        self.worktree_manager.close()
        self.interaction_evidence.close()
        self.driver_manager.close()
        self.interaction_sessions.close()
        self.approval_store.close()
        return memory_closed and mcp_closed

    def shutdown(self) -> bool:
        """Synchronous resource shutdown for CLI and sync reset paths."""
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            with self._sync_lock:
                loop = self._sync_loop
                thread = self._sync_thread
            if loop is None:
                return asyncio.run(self.ashutdown())
            result = asyncio.run_coroutine_threadsafe(
                self.ashutdown(),
                loop,
            ).result()
            loop.call_soon_threadsafe(loop.stop)
            if thread is not None:
                thread.join(timeout=5)
            return result
        raise RuntimeError(
            "AgentGraph.shutdown() cannot run inside an event loop; "
            "use 'await runtime.ashutdown()' instead."
        )

    def invoke(
        self,
        user_input: str,
        recent_context: list[dict[str, str]] | None = None,
        *,
        thread_id: str = "default",
        incoming_messages: list[dict[str, str]] | None = None,
        attachments: dict[str, Any] | None = None,
        progress_callback: Callable[[dict[str, Any]], None] | None = None,
        cancellation_event: Event | None = None,
        project_context: dict[str, Any] | None = None,
        run_id: str = "",
        approval_broker: ApprovalBroker | None = None,
        collaboration_mode: CollaborationMode = "build",
        task_permissions: dict[str, Any] | None = None,
    ) -> AgentState:
        """Compatibility wrapper for synchronous callers."""
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            pass
        else:
            raise RuntimeError(
                "AgentGraph.invoke() cannot run inside an event loop; "
                "use 'await runtime.ainvoke(...)' instead."
            )
        with self._sync_lock:
            if self._sync_loop is None:
                loop = asyncio.new_event_loop()
                thread = Thread(
                    target=loop.run_forever,
                    name="bigbox-async-runtime",
                    daemon=True,
                )
                thread.start()
                self._sync_loop = loop
                self._sync_thread = thread
            loop = self._sync_loop
        future = asyncio.run_coroutine_threadsafe(
            self.ainvoke(
                user_input,
                recent_context,
                thread_id=thread_id,
                incoming_messages=incoming_messages,
                attachments=attachments,
                progress_callback=progress_callback,
                cancellation_event=cancellation_event,
                project_context=project_context,
                run_id=run_id,
                approval_broker=approval_broker,
                collaboration_mode=collaboration_mode,
                task_permissions=task_permissions,
            ),
            loop,
        )
        return future.result()

    async def ainvoke(
        self,
        user_input: str,
        recent_context: list[dict[str, str]] | None = None,
        *,
        thread_id: str = "default",
        incoming_messages: list[dict[str, str]] | None = None,
        attachments: dict[str, Any] | None = None,
        progress_callback: Callable[[dict[str, Any]], None] | None = None,
        cancellation_event: Event | None = None,
        project_context: dict[str, Any] | None = None,
        run_id: str = "",
        approval_broker: ApprovalBroker | None = None,
        collaboration_mode: CollaborationMode = "build",
        task_permissions: dict[str, Any] | None = None,
    ) -> AgentState:
        """Run one request asynchronously and persist its conversation record."""
        effective_run_id = run_id or uuid4().hex
        checkpoint_thread_id = f"{thread_id}:{effective_run_id}"
        effective_task_permissions = load_task_permission_policy(
            task_permissions,
            self.permission_roots,
        )
        await self.astart()
        prior_status = await self.checkpoints.get_status(checkpoint_thread_id)
        config = {
            "recursion_limit": 100,
            "configurable": {"thread_id": checkpoint_thread_id},
        }
        if prior_status and prior_status["status"] == "complete":
            assert self.graph is not None
            snapshot = await self.graph.aget_state(config)
            return snapshot.values
        if prior_status and prior_status["status"] == "recoverable":
            assert self.graph is not None
            snapshot = await self.graph.aget_state(config)
            checkpoint_mode = snapshot.values.get("collaboration_mode", "build")
            if checkpoint_mode != collaboration_mode:
                raise ValueError(
                    "Recoverable run collaboration mode cannot change before resume"
                )
            checkpoint_permissions = load_task_permission_policy(
                snapshot.values.get("task_permissions"),
                self.permission_roots,
            )
            if checkpoint_permissions["revision"] != effective_task_permissions["revision"]:
                raise ValueError(
                    "Recoverable run task permissions cannot change before resume"
                )
        await self.checkpoints.record_run(
            checkpoint_thread_id=checkpoint_thread_id,
            conversation_thread_id=thread_id,
            run_id=effective_run_id,
            status="running",
        )
        messages = incoming_messages or [
            *(recent_context or []),
            {"role": "user", "content": user_input},
        ]
        hook_cwd = Path(
            (project_context or {}).get("project_path") or self.permission_workspace
        ).resolve()
        cancellation_token = bind_cancellation(cancellation_event)
        emitter = RunEventEmitter(effective_run_id, progress_callback)
        context_token = bind_run_context(
            RunContext(
                run_id=effective_run_id,
                conversation_thread_id=thread_id,
                checkpoint_thread_id=checkpoint_thread_id,
                event_emitter=emitter,
                approval_broker=approval_broker or self.approval_broker,
                working_directory=hook_cwd,
            )
        )
        try:
            emitter.emit(
                {
                    "type": "run_started",
                    "conversation_thread_id": thread_id,
                    "checkpoint_thread_id": checkpoint_thread_id,
                }
            )
            raise_if_cancelled()
            # Scan and hash plugin definitions once per user turn. Tool and child
            # events reuse this immutable snapshot, while direct edits are seen
            # before the next turn begins.
            self.hook_manager.invalidate()
            lifecycle_contexts: list[str] = []
            lifecycle_stop_reason = ""
            session_source = self.hook_manager.begin_session(thread_id)
            if session_source is not None:
                session_runs = await self.hook_manager.run(
                    "SessionStart",
                    self._hook_payload(
                        "SessionStart", thread_id, effective_run_id, hook_cwd,
                        collaboration_mode, source=session_source,
                    ),
                    cwd=hook_cwd,
                    matcher_value=session_source,
                    session_id=thread_id,
                )
                context, stop_reason = self.hook_manager.context(
                    session_runs, "SessionStart"
                )
                if context:
                    lifecycle_contexts.append(context)
                lifecycle_stop_reason = stop_reason or lifecycle_stop_reason
            prompt_runs = await self.hook_manager.run(
                "UserPromptSubmit",
                self._hook_payload(
                    "UserPromptSubmit", thread_id, effective_run_id, hook_cwd,
                    collaboration_mode, prompt=user_input,
                ),
                cwd=hook_cwd,
                session_id=thread_id,
            )
            context, stop_reason = self.hook_manager.context(
                prompt_runs, "UserPromptSubmit"
            )
            if context:
                lifecycle_contexts.append(context)
            lifecycle_stop_reason = stop_reason or lifecycle_stop_reason
            assert self.graph is not None
            initial_state: AgentState | None = (
                None
                if prior_status and prior_status["status"] == "recoverable"
                else {
                    "user_input": user_input,
                    "recent_context": self.context_engine.recent_messages(
                        thread_id,
                        messages,
                    )[:-1],
                    "thread_id": thread_id,
                    "incoming_messages": messages,
                    "attachments": attachments or {},
                    "iteration": 0,
                    "execution_trace": [],
                    "verification": {},
                    "final_result": {},
                    "execution_outcome": {
                        "status": "pending",
                        "evidence": [],
                        "draft": "",
                        "tool_trace": [],
                    },
                    "execution_metadata": {},
                    "final_response": {},
                    "execution_plan": {},
                    "project_context": project_context or {},
                    "goal": self.goal_store.unfinished(thread_id) or {},
                    "collaboration_mode": collaboration_mode,
                    "task_permissions": effective_task_permissions,
                    "lifecycle_context": "\n".join(lifecycle_contexts)[:80_000],
                    "lifecycle_stop_reason": lifecycle_stop_reason,
                    "subtasks": [],
                    "subtask_index": 0,
                }
            )
            state: AgentState = await self.graph.ainvoke(
                initial_state,
                config=config,
            )
            stop_runs = await self.hook_manager.run(
                "Stop",
                self._hook_payload(
                    "Stop", thread_id, effective_run_id, hook_cwd,
                    collaboration_mode,
                    stop_hook_active=bool(lifecycle_stop_reason),
                ),
                cwd=hook_cwd,
                session_id=thread_id,
            )
            _context, stop_reason = self.hook_manager.context(stop_runs, "Stop")
            if stop_reason:
                state["final_result"]["status"] = "incomplete"
                state["final_result"]["hook_stop_reason"] = stop_reason
        except asyncio.CancelledError as exc:
            effective_broker = approval_broker or self.approval_broker
            for child in self.subagent_store.list(parent_run_id=effective_run_id):
                effective_broker.cancel_run(
                    f"{effective_run_id}:subagent:{child['subagent_id']}"
                )
            recoverable = await self.checkpoints.has_checkpoint(checkpoint_thread_id)
            await self.checkpoints.record_run(
                checkpoint_thread_id=checkpoint_thread_id,
                conversation_thread_id=thread_id,
                run_id=effective_run_id,
                status="recoverable" if recoverable else "failed",
                last_node=await self.checkpoints.latest_node(checkpoint_thread_id),
            )
            emitter.emit(
                {
                    "type": "run_failed",
                    "error_type": type(exc).__name__,
                    "message": "Run cancelled",
                }
            )
            raise
        except Exception as exc:
            recoverable = await self.checkpoints.has_checkpoint(checkpoint_thread_id)
            await self.checkpoints.record_run(
                checkpoint_thread_id=checkpoint_thread_id,
                conversation_thread_id=thread_id,
                run_id=effective_run_id,
                status="recoverable" if recoverable else "failed",
                last_node=await self.checkpoints.latest_node(checkpoint_thread_id),
            )
            emitter.emit(
                {
                    "type": "run_failed",
                    "error_type": type(exc).__name__,
                    "message": str(exc)[:240],
                }
            )
            raise
        finally:
            reset_run_context(context_token)
            reset_cancellation(cancellation_token)
        await asyncio.to_thread(
            self.memory.add_conversation,
            user_input=user_input,
            task_type=state["task_type"],
            agent=state["selected_agent"],
            result=state["final_result"],
            thread_id=thread_id,
            project_context=state.get("project_context", {}),
        )
        final_status = str(state["final_result"].get("status") or "unknown")
        blocked_reason = str((state.get("verification") or {}).get("reason") or "").strip()
        active_goal = await asyncio.to_thread(self.goal_store.unfinished, thread_id)
        goal_audit = None
        if active_goal is not None and active_goal["status"] == "active":
            prior_evidence = await asyncio.to_thread(
                self.goal_store.recent_evidence,
                thread_id,
            )
            goal_audit = await self.goal_auditor.assess(
                active_goal,
                state["final_result"],
                state.get("verification") or {},
                prior_evidence,
            )
        goal = await asyncio.to_thread(
            self.goal_store.record_run,
            thread_id,
            run_id=effective_run_id,
            status="blocked" if final_status == "incomplete" and blocked_reason else final_status,
            evidence=list(state["final_result"].get("evidence") or []),
        )
        if goal is not None and goal["status"] == "active" and goal_audit is not None:
            goal = await asyncio.to_thread(
                self.goal_store.record_audit,
                thread_id,
                run_id=effective_run_id,
                decision=goal_audit["decision"],
                reason=goal_audit["reason"] or blocked_reason,
                progress_sha256=goal_audit["progress_sha256"],
                evidence=goal_audit["evidence"],
                criterion_evidence=goal_audit["criterion_evidence"],
                continuation_delay_seconds=(
                    self.goal_continuation_delay_seconds
                ),
            )
        if goal is not None:
            state["goal"] = goal
        permission_decisions = []
        current_permission_events: list[dict[str, Any]] = []
        seen_permission_decisions: set[tuple[Any, ...]] = set()
        for iteration in state.get("execution_trace", []):
            for tool in iteration.get("tools", []):
                current_permission_events.extend(
                    projected
                    for event in tool.get("permission_events", [])
                    if (projected := project_permission_event(event)) is not None
                )
                decision = tool.get("permission_decision")
                if isinstance(decision, dict):
                    projected = {"tool": tool.get("name"), **decision}
                    identity = tuple(
                        projected.get(key)
                        for key in (
                            "tool",
                            "code",
                            "scope",
                            "category",
                            "operation",
                            "rule_sha256",
                        )
                    )
                    if identity not in seen_permission_decisions:
                        permission_decisions.append(projected)
                        seen_permission_decisions.add(identity)
        permission_decisions = permission_decisions[-50:]
        previous_state = (
            self.context_engine.sessions.load(thread_id).get("state") or {}
        )
        previous_permission_events = [
            projected
            for event in previous_state.get("permission_events", [])
            if (projected := project_permission_event(event)) is not None
        ]
        permission_events_by_id = {
            str(event["event_id"]): event for event in previous_permission_events
        }
        permission_events_by_id.update(
            {
                str(event["event_id"]): event
                for event in current_permission_events
            }
        )
        permission_events = sorted(
            permission_events_by_id.values(),
            key=lambda event: float(event.get("occurred_at") or 0),
        )[-200:]
        await asyncio.to_thread(
            self.context_engine.record_turn,
            thread_id=thread_id,
            incoming_messages=messages,
            assistant_content=state["final_result"]["result"],
            task_state={
                "task_type": state["task_type"],
                "agent": state["selected_agent"],
                "route_reason": state["route_reason"],
                "project_context": state.get("project_context", {}),
                "goal": state.get("goal", {}),
                "collaboration_mode": state.get("collaboration_mode", "build"),
                "task_permissions": state.get("task_permissions", {}),
                "permission_decisions": permission_decisions,
                "permission_events": permission_events,
            },
        )
        if self.summary_scheduler is not None:
            try:
                self.summary_scheduler(thread_id)
            except Exception as exc:  # noqa: BLE001 - summary cannot fail the run
                self.summary_schedule_error = type(exc).__name__
        await self.checkpoints.record_run(
            checkpoint_thread_id=checkpoint_thread_id,
            conversation_thread_id=thread_id,
            run_id=effective_run_id,
            status="complete",
            last_node="finalize",
        )
        return state

    @staticmethod
    def _hook_payload(
        event: str,
        thread_id: str,
        run_id: str,
        cwd: Path,
        collaboration_mode: CollaborationMode,
        **values: Any,
    ) -> dict[str, Any]:
        return {
            "session_id": thread_id,
            "transcript_path": None,
            "cwd": str(cwd),
            "hook_event_name": event,
            "turn_id": run_id,
            "model": "bigbox-runtime",
            "permission_mode": "plan" if collaboration_mode == "plan" else "default",
            **values,
        }


def build_graph(
    settings: Settings | None = None,
    *,
    capability_manager: CapabilityManager | None = None,
    guidance_loader: ProjectGuidanceLoader | None = None,
) -> AgentGraph:
    """Create and compile the v0.1 multi-Agent workflow."""
    settings = settings or get_settings()
    capability_manager = capability_manager or CapabilityManager(
        runtime_workspace=settings.resolved_agent_workspace,
        admin_policy_path=settings.managed_permission_policy_path,
    )
    guidance_loader = guidance_loader or ProjectGuidanceLoader()
    provider_circuits = ProviderCircuitBreaker(
        settings.bigbox_memory_dir / "provider_circuits.sqlite",
        half_open_lease_seconds=settings.provider_circuit_half_open_lease_seconds,
    )
    raw_model_candidates = create_chat_model_candidates(settings)
    model_candidates = [
        (provider_name, protect_model(candidate, provider_name, settings, provider_circuits))
        for provider_name, candidate in raw_model_candidates
    ]
    provider_circuit_keys = {
        provider_circuit_key(settings, provider_name)
        for provider_name, _candidate in model_candidates
    }
    model = model_candidates[0][1] if model_candidates else None
    primary_is_native = bool(
        raw_model_candidates
        and (
            getattr(raw_model_candidates[0][1], "model_name", None)
            or getattr(raw_model_candidates[0][1], "model", None)
        )
    )
    fast_model = (
        protect_model(
            create_fast_chat_model(settings),
            resolve_model_runtime(settings).effective_provider,
            settings,
            provider_circuits,
        )
        if primary_is_native
        else None
    )
    decision_model = protect_model(
        create_decision_model(settings),
        resolve_model_runtime(settings).effective_provider,
        settings,
        provider_circuits,
    )
    usage = UsageManager(
        settings.usage_log_path,
        max_bytes=settings.usage_log_max_bytes,
    )
    provider = resolve_model_runtime(settings).effective_provider
    resolution = resolve_model_runtime(settings)
    model_router = TaskModelRouter(
        mode=settings.model_routing_mode,
        provider=provider,
        primary_model=resolution.effective_model,
        fast_model=resolution.decision_model,
        long_context_ratio=settings.model_routing_long_context_ratio,
    )
    permissions = capability_manager.snapshot()["permissions"]
    permission_workspace = settings.resolved_agent_workspace
    root_candidates = [
        permission_workspace,
        *[Path(item).resolve() for item in permissions["roots"]],
        settings.resolved_managed_worktree_root,
    ]
    admin_status = permissions.get("admin_policy", {}).get("status", "inactive")
    if admin_status == "active" and permissions.get("admin_policy", {}).get(
        "roots_restricted", False
    ):
        effective_roots = [Path(item).resolve() for item in permissions["roots"]]
        root_candidates = [
            candidate
            for candidate in root_candidates
            if any(
                candidate == root or root in candidate.parents
                for root in effective_roots
            )
        ]
    elif admin_status == "invalid_blocked":
        root_candidates = []
    permission_roots = list(dict.fromkeys(Path(item).resolve() for item in root_candidates))
    granular_path_rules = bool(
        permissions.get("denied_paths")
        or permissions.get("read_only_paths")
        or permissions.get("rules_status") == "invalid_blocked"
        or permissions.get("admin_policy", {}).get("roots_restricted", False)
    )
    agent_map = dict(DEFAULT_AGENT_MAP)
    if permissions["execution_owner"] == "manager":
        agent_map["coding"] = "manager_agent"
    router = AdaptiveRouter(
        mode=settings.router_mode,
        decision_model=decision_model,
        confidence_floor=settings.router_confidence_floor,
        timeout_seconds=settings.decision_timeout_seconds,
        usage=usage,
        usage_provider=provider,
        rule_router=AgentRouter(agent_map=agent_map),
    )
    tool_output_store = ToolOutputStore(
        settings.bigbox_memory_dir / "tool_outputs",
        single_file_max_bytes=settings.tool_output_single_file_max_bytes,
        total_max_bytes=settings.tool_output_total_max_bytes,
    )
    mcp_bridge = (
        MCPBridge(
            capability_manager.configured_mcp_servers(),
            connect_timeout_seconds=settings.mcp_connect_timeout_seconds,
            call_timeout_seconds=settings.mcp_call_timeout_seconds,
            require_approval=settings.mcp_require_approval,
        )
        if settings.enable_mcp_tools and not granular_path_rules
        else None
    )
    mcp_tools = mcp_bridge.start() if mcp_bridge is not None else []
    subagent_store = SubagentStore(settings.bigbox_memory_dir / "subagents.sqlite")
    collaboration_tools = ToolRegistry()

    def spawn_subagent(agent: str, task_type: str, request: str) -> dict[str, Any]:
        """Spawn a bounded sibling child under the current parent run authority."""
        context = current_subagent_context()
        if context is None:
            raise RuntimeError("Dynamic subagents are only available inside a live parent run")
        child = subagent_store.spawn_dynamic(
            thread_id=context.thread_id,
            parent_run_id=context.parent_run_id,
            sender_subagent_id=context.sender_subagent_id,
            agent=agent,
            task_type=task_type,
            request=request,
            authority=context.authority,
            max_per_run=settings.subagent_max_per_run,
        )
        return {
            "subagent_id": child["subagent_id"],
            "status": child["status"],
            "agent": child["agent"],
            "task_type": child["task_type"],
        }

    def send_subagent_message(recipient_subagent_id: str, text: str) -> dict[str, Any]:
        """Send a FIFO message to a sibling in the same parent run."""
        context = current_subagent_context()
        if context is None or context.sender_subagent_id is None:
            raise RuntimeError("Peer messaging requires a live child-agent identity")
        return subagent_store.send_peer_message(
            context.sender_subagent_id,
            recipient_subagent_id,
            text,
        )

    def list_sibling_subagents() -> list[dict[str, Any]]:
        """List bounded sibling identities and states without exposing authority details."""
        context = current_subagent_context()
        if context is None:
            raise RuntimeError("Sibling listing requires a live parent run")
        return [
            {
                "subagent_id": item["subagent_id"],
                "agent": item["agent"],
                "task_type": item["task_type"],
                "status": item["status"],
                "request": item["request"][:500],
            }
            for item in subagent_store.list(parent_run_id=context.parent_run_id)
        ]

    collaboration_tools.register_function(
        spawn_subagent,
        name="spawn_subagent",
        description=(
            "在当前父任务的原权限范围内动态增派一个子 Agent。"
            "仅在出现新的独立工作时使用；总量和可用 Agent 由运行时限制。"
        ),
        risk=ToolRisk("read", "动态增派同权限子 Agent", "never"),
    )
    collaboration_tools.register_function(
        send_subagent_message,
        name="send_subagent_message",
        description="向同一父任务内仍在运行的兄弟子 Agent 发送有界消息。",
        risk=ToolRisk("read", "向兄弟子 Agent 发送任务内消息", "never"),
    )
    collaboration_tools.register_function(
        list_sibling_subagents,
        name="list_sibling_subagents",
        description="列出同一父任务的子 Agent 身份、职责和当前状态。",
        risk=ToolRisk("read", "查看兄弟子 Agent 状态", "never"),
    )
    skill_tools = build_skill_tools(capability_manager)
    agent_tools = [
        *build_agent_tools(
            settings,
            tool_output_store=tool_output_store,
        ),
        *skill_tools,
        *mcp_tools,
        *collaboration_tools.all(),
    ]
    worktree_allowed_roots = [
        settings.resolved_agent_workspace,
        *permissions["roots"],
    ]
    if permissions.get("admin_policy", {}).get("roots_restricted", False):
        worktree_allowed_roots = [Path(item).resolve() for item in permissions["roots"]]
    worktree_manager = WorktreeManager(
        settings.resolved_managed_worktree_root,
        settings.bigbox_memory_dir / "worktrees.sqlite",
        allowed_project_roots=worktree_allowed_roots,
    )
    driver_manager = DriverInstallManager(
        settings.bigbox_memory_dir / "interaction_drivers.sqlite",
        install_root=settings.bigbox_memory_dir / "drivers",
        profile_root=settings.bigbox_memory_dir / "interaction_profiles",
    )
    interaction_sessions = InteractionSessionStore(
        settings.bigbox_memory_dir / "interaction_sessions.sqlite",
        profiles_root=settings.bigbox_memory_dir / "interaction_profiles",
        drivers=driver_manager,
    )
    workspace_tools = build_workspace_tools(
        settings,
        capability_manager=capability_manager,
        additional_roots=[settings.resolved_managed_worktree_root],
        worktree_manager=worktree_manager,
        driver_manager=driver_manager,
        interaction_sessions=interaction_sessions,
    )
    capabilities = {
        "manager_agent": [
            tool.name
            for tool in (
                [*agent_tools, *workspace_tools] if permissions["manager_access"] else agent_tools
            )
        ],
        "knowledge_agent": [tool.name for tool in agent_tools],
        "creative_agent": [tool.name for tool in agent_tools],
        "work_agent": [tool.name for tool in [*agent_tools, *workspace_tools]],
    }
    planner = AdaptivePlanner(
        mode=settings.planner_mode,
        decision_model=decision_model,
        timeout_seconds=settings.decision_timeout_seconds,
        usage=usage,
        usage_provider=provider,
    )
    verifier = AdaptiveVerifier(
        mode=settings.verifier_mode,
        decision_model=decision_model,
        timeout_seconds=settings.decision_timeout_seconds,
        usage=usage,
        usage_provider=provider,
    )
    final_response_composer = FinalResponseComposer(
        model,
        provider,
        usage,
        fast_model=fast_model,
    )
    manager = ManagerAgent(
        model,
        provider,
        tools=([*agent_tools, *workspace_tools] if permissions["manager_access"] else agent_tools),
        usage=usage,
        tool_output_store=tool_output_store,
    )
    agents: dict[str, AgentProtocol] = {
        "manager_agent": manager,
        "knowledge_agent": KnowledgeAgent(
            model,
            provider,
            tools=agent_tools,
            usage=usage,
            tool_output_store=tool_output_store,
        ),
        "work_agent": WorkAgent(
            model,
            provider,
            tools=[*agent_tools, *workspace_tools],
            usage=usage,
            tool_output_store=tool_output_store,
        ),
        "creative_agent": CreativeAgent(
            model,
            provider,
            tools=agent_tools,
            usage=usage,
            tool_output_store=tool_output_store,
        ),
    }
    memory = build_memory_manager(settings)
    sessions = SessionStore(settings.bigbox_memory_dir / "sessions")
    context_engine = ContextEngine(
        memory,
        sessions,
        max_tokens=settings.context_max_tokens,
        recent_message_limit=settings.context_recent_messages,
        long_term_limit=settings.context_long_term_limit,
        knowledge_limit=settings.context_knowledge_limit,
        recent_item_tokens=settings.context_recent_item_tokens,
        memory_item_tokens=settings.context_memory_item_tokens,
        knowledge_item_tokens=settings.context_knowledge_item_tokens,
        tool_item_tokens=settings.context_tool_item_tokens,
    )
    summarizer = SessionSummarizer(
        sessions,
        fast_model or model,
        provider,
        usage,
        model_name=(resolution.decision_model if fast_model is not None else resolution.effective_model),
    )
    checkpoint_runtime = CheckpointRuntime(
        settings.bigbox_memory_dir / "checkpoints.sqlite",
        enabled=settings.checkpoint_enabled,
    )
    action_ledger = ActionLedger(
        settings.bigbox_memory_dir / "actions.sqlite",
        enabled=settings.action_ledger_enabled,
    )
    goal_store = GoalStore(
        settings.bigbox_memory_dir / "goals.sqlite",
        default_interval_seconds=settings.goal_continuation_delay_seconds,
    )
    goal_auditor = GoalCompletionAuditor(
        model,
        usage=usage,
        usage_provider=provider,
        timeout_seconds=settings.decision_timeout_seconds,
    )
    subagent_controls = SubagentControlRegistry()
    interaction_evidence = InteractionEvidenceStore(
        settings.bigbox_memory_dir / "interactions.sqlite"
    )
    action_ledger.reconcile_interrupted()
    for agent in agents.values():
        agent.model_fallbacks = model_candidates[1:]
        agent.fast_model = fast_model
        agent.action_ledger = action_ledger
        agent.interaction_evidence = interaction_evidence
        agent.permission_workspace = permission_workspace
        agent.permission_roots = permission_roots
        agent.global_permission_policy = permissions
        agent.hook_manager = capability_manager.hook_manager
        agent.hook_cwd = permission_workspace

    async def lifecycle_gate_node(state: AgentState) -> AgentState:
        reason = str(state.get("lifecycle_stop_reason") or "").strip()
        if not reason:
            return {}
        result = {
            "status": "incomplete",
            "agent": "manager_agent",
            "role": "知知",
            "task_type": "conversation",
            "mode": provider,
            "request": state["user_input"],
            "evidence": [],
            "tool_trace": [],
            "result": reason,
            "collaboration_mode": state.get("collaboration_mode", "build"),
        }
        return {
            "task_type": "conversation",
            "selected_agent": "manager_agent",
            "route_reason": "lifecycle_hook_stopped",
            "execution_plan": {"steps": [], "source": "lifecycle_hook"},
            "execution_outcome": execution_outcome_from_result(result),
            "execution_metadata": result,
            "verification": {
                "status": "incomplete",
                "retry": False,
                "reason": reason,
                "evidence": [],
            },
            "iteration": 0,
            "execution_trace": [],
            "final_result": result,
        }

    async def manager_node(state: AgentState) -> AgentState:
        run_context = current_run_context()
        emitter = run_context.event_emitter if run_context else None
        if emitter:
            emitter.emit({"type": "node_started", "node": "manager"})
        scoped_input = state["user_input"] + ProjectCatalog.render_context(
            state.get("project_context", {})
        )
        result = {"manager_result": manager.receive(scoped_input)}
        if emitter:
            emitter.emit({"type": "node_finished", "node": "manager"})
        return result

    async def router_node(state: AgentState) -> AgentState:
        run_context = current_run_context()
        emitter = run_context.event_emitter if run_context else None
        if emitter:
            emitter.emit({"type": "node_started", "node": "router"})
        outcome = await router.route_with_context(
            state["user_input"],
            state.get("recent_context"),
        )
        decision = outcome.selected
        observation = outcome.observation()
        if emitter:
            emitter.emit(
                {
                    "type": "route_decided",
                    "task_type": decision.task_type,
                    "agent": decision.agent_name,
                    "reason": decision.reason,
                    "observation": observation,
                }
            )
            emitter.emit({"type": "node_finished", "node": "router"})
        return {
            "task_type": decision.task_type,
            "selected_agent": decision.agent_name,
            "route_reason": decision.reason,
            "route_observation": observation,
        }

    async def planner_node(state: AgentState) -> AgentState:
        run_context = current_run_context()
        emitter = run_context.event_emitter if run_context else None
        if emitter:
            emitter.emit({"type": "node_started", "node": "planner"})
        plan = await planner.plan(
            state["user_input"],
            state["task_type"],
            capabilities[state["selected_agent"]],
        )
        if emitter:
            emitter.emit({"type": "plan_ready", "plan": plan})
            emitter.emit({"type": "node_finished", "node": "planner"})
        return {"execution_plan": plan}

    async def decompose_node(state: AgentState) -> AgentState:
        run_context = current_run_context()
        emitter = run_context.event_emitter if run_context else None
        if emitter:
            emitter.emit({"type": "node_started", "node": "decompose"})
        subtasks = decompose_independent_subtasks(state["user_input"])
        if len(subtasks) > 1:
            parent_run_id = run_context.run_id if run_context else state["thread_id"]
            authority = {
                "inherit_parent_approval": True,
                "project_context": state.get("project_context", {}),
                "collaboration_mode": state.get("collaboration_mode", "build"),
                "task_permissions": state.get("task_permissions", {}),
                "allowed_agents": sorted(capabilities),
                "max_concurrency": settings.subagent_max_concurrency,
            }
            durable_subtasks = []
            for item in subtasks:
                # Every production-decomposed child has a durable DAG node.  The
                # stable logical ID makes a later turn reuse verified evidence;
                # imported/explicit dependency state is retained by create_task.
                subagent_store.create_task(
                    logical_task_id=item["id"],
                    thread_id=state["thread_id"],
                    parent_run_id=parent_run_id,
                    agent=item["agent"],
                    task_type=item["task_type"],
                    request=item["request"],
                    authority=authority,
                )
                child = subagent_store.create(
                    logical_id=item["id"],
                    thread_id=state["thread_id"],
                    parent_run_id=parent_run_id,
                    agent=item["agent"],
                    task_type=item["task_type"],
                    request=item["request"],
                    authority=authority,
                )
                durable_subtasks.append({**item, "subagent_id": child["subagent_id"]})
            subtasks = durable_subtasks
        if emitter:
            emitter.emit(
                {
                    "type": "subtasks_decomposed",
                    "count": len(subtasks),
                    "subtasks": [
                        {
                            "id": item["id"],
                            "request": item["request"],
                            "task_type": item["task_type"],
                            "agent": item["agent"],
                            "subagent_id": item.get("subagent_id"),
                        }
                        for item in subtasks
                    ],
                }
            )
            emitter.emit({"type": "node_finished", "node": "decompose"})
        return {"subtasks": subtasks, "subtask_index": 0}

    async def parallel_subtasks_node(state: AgentState) -> AgentState:
        """Run independent children concurrently with isolated result state."""
        run_context = current_run_context()
        emitter = run_context.event_emitter if run_context else None
        if emitter:
            emitter.emit({"type": "node_started", "node": "parallel_subtasks"})
        semaphore = asyncio.Semaphore(settings.subagent_max_concurrency)

        async def execute_inner(index: int, original: SubtaskState):
            current = dict(original)
            subagent_id = current.get("subagent_id")
            if not subagent_id and current.get("status") in {
                "complete", "incomplete", "cancelled"
            }:
                return current, []
            if subagent_id:
                durable = subagent_store.get(subagent_id)
                if durable["status"] in {"complete", "incomplete"}:
                    current["status"] = durable["status"]
                    current["result"] = durable["result"]
                    current["verification"] = durable["verification"]
                    return current, []

            async with semaphore:
                if subagent_id:
                    durable = subagent_store.get(subagent_id)
                    if durable["status"] in {"complete", "incomplete", "cancelled"}:
                        current["status"] = durable["status"]
                        current["result"] = durable["result"]
                        current["verification"] = durable["verification"]
                        return current, []
                    subagent_controls.register(subagent_id)
                    live_task = asyncio.current_task()
                    if live_task is not None:
                        live_task.add_done_callback(
                            lambda _task, child_id=subagent_id: (
                                subagent_controls.unregister(child_id)
                            )
                        )
                plan = build_execution_plan(current["request"], current["task_type"])
                dag_claim = None
                dag_owner = ""
                dag_node = (
                    subagent_store.get_task_by_logical(
                        state["thread_id"], str(current.get("id") or "")
                    )
                    if subagent_id
                    else None
                )
                if subagent_id and dag_node is not None:
                    # DAG-gated start: only a ready node claimed under a lease may run.
                    dag_owner = (
                        f"{run_context.run_id if run_context else state['thread_id']}"
                        f":subagent:{subagent_id}"
                    )
                    if dag_node["status"] == "complete":
                        current["status"] = "complete"
                        current["result"] = {
                            "result": dag_node.get("result_preview") or "DAG 节点已完成"
                        }
                        current["verification"] = {
                            "status": "complete",
                            "reason": "DAG 节点在先前轮次已完成",
                            "retry": False,
                        }
                        return current, []
                    if dag_node["status"] not in {"ready", "claimed"}:
                        reason = _dag_wait_reason(dag_node)
                        current["status"] = "incomplete"
                        current["result"] = {"result": f"子任务未启动：{reason}"}
                        current["verification"] = {
                            "status": "incomplete",
                            "reason": reason,
                            "retry": False,
                        }
                        if emitter:
                            emitter.emit(
                                {
                                    "type": "subtask_waiting",
                                    "subtask_id": current["id"],
                                    "subagent_id": subagent_id,
                                    "subtask_index": index,
                                    "reason": reason,
                                }
                            )
                        return current, []
                    dag_claim = subagent_store.claim_task(
                        dag_node["task_id"], owner=dag_owner, lease_seconds=3_600
                    )
                    if dag_claim is None:
                        reason = "DAG 节点认领冲突"
                        current["status"] = "incomplete"
                        current["result"] = {"result": f"子任务未启动：{reason}"}
                        current["verification"] = {
                            "status": "incomplete",
                            "reason": reason,
                            "retry": False,
                        }
                        return current, []

                def settle_dag(outcome: str) -> None:
                    """Write the child's terminal state back to its claimed DAG node."""
                    if dag_claim is None:
                        return
                    try:
                        if outcome == "cancelled":
                            subagent_store.cancel_task(dag_claim["task_id"])
                        else:
                            subagent_store.complete_task(
                                dag_claim["task_id"],
                                owner=dag_owner,
                                status="complete" if outcome == "complete" else "incomplete",
                                output_evidence={
                                    "summary": str(
                                        (current.get("result") or {}).get("result") or ""
                                    )[:1_000],
                                    "verification": str(
                                        (current.get("verification") or {}).get("status")
                                        or outcome
                                    ),
                                },
                            )
                    except (KeyError, RuntimeError):
                        # A concurrent revise/cancel may have moved the node already.
                        pass

                if subagent_id:
                    subagent_store.start(subagent_id)
                    subagent_store.add_message(
                        subagent_id,
                        direction="parent_to_child",
                        kind="request",
                        payload={"request": current["request"], "execution_plan": plan},
                    )
                if emitter:
                    emitter.emit(
                        {
                            "type": "subtask_started",
                            "subtask_id": current["id"],
                            "subagent_id": subagent_id,
                            "subtask_index": index,
                            "agent": current["agent"],
                        }
                    )

                project_context = state.get("project_context", {})
                guidance_documents = []
                if project_context.get("project_path"):
                    project_root = project_context["project_path"]
                    guidance_documents = guidance_loader.load(
                        project_root,
                        Path(project_root) / (project_context.get("relative_path") or "."),
                    )
                active_goal = goal_store.unfinished(state["thread_id"]) or {}
                memory_scope = project_memory_scope(project_context)
                bundle = context_engine.assemble(
                    thread_id=state["thread_id"],
                    query=current["request"],
                    agent=current["agent"],
                    task_type=current["task_type"],
                    incoming_messages=state["incoming_messages"],
                    project_guidance=guidance_loader.render(guidance_documents),
                    project_guidance_sources=[item.path for item in guidance_documents],
                    memory_namespace=(
                        f"project:{memory_scope['project_id']}"
                        if memory_scope["project_id"]
                        else "global"
                    ),
                    goal=active_goal,
                )
                directive = (
                    f"执行计划：{'；'.join(plan['steps'])}。"
                    "这是父任务授权范围内的独立子任务；不得扩大项目、工具或审批权限。"
                    "直接推进低风险已授权操作，高风险动作仍使用父任务审批。"
                    + ProjectCatalog.render_context(project_context)
                )
                lifecycle_context = str(current.get("lifecycle_context") or "").strip()
                if lifecycle_context:
                    directive += f" 子 Agent 生命周期上下文：{lifecycle_context}"
                if state.get("collaboration_mode") == "plan":
                    directive += (
                        " 当前父任务为 Plan 模式：只调查、分析并形成计划；"
                        "不得写文件、执行命令、删除内容或进行外部写操作。"
                    )
                task_root_aliases = []
                source_project = project_context.get("source_project_path")
                active_project = project_context.get("project_path")
                if (
                    project_context.get("worktree_id")
                    and source_project
                    and active_project
                    and Path(source_project).resolve() != Path(active_project).resolve()
                ):
                    task_root_aliases.append((str(source_project), str(active_project)))
                iteration = 0
                trace = []
                verification = {}
                if subagent_id:
                    checkpoint = subagent_store.get(subagent_id).get("checkpoint") or {}
                    iteration = int(checkpoint.get("completed_iterations") or 0)
                    trace = list(checkpoint.get("trace") or [])[:20]
                    prior_directive = str(checkpoint.get("directive_suffix") or "")[:4_000]
                    if prior_directive:
                        directive += prior_directive
                    recovered_verification = checkpoint.get("verification") or {}
                    recovered_result = checkpoint.get("bounded_result") or {}
                    if (
                        checkpoint.get("phase") == "verified"
                        and recovered_result
                        and not recovered_verification.get("retry")
                    ):
                        current["status"] = recovered_verification.get(
                            "status", "incomplete"
                        )
                        current["result"] = recovered_result
                        current["verification"] = recovered_verification
                        finished = subagent_store.finish_if_no_pending_instructions(
                            subagent_id,
                            status=current["status"],
                            result=current["result"],
                            verification=current["verification"],
                        )
                        if finished is not None:
                            settle_dag(current["status"])
                            subagent_store.add_message(
                                subagent_id,
                                direction="child_to_parent",
                                kind="result",
                                payload={
                                    "result": current["result"],
                                    "verification": current["verification"],
                                    "recovered_from_checkpoint": True,
                                },
                            )
                            if emitter:
                                emitter.emit(
                                    {
                                        "type": "subtask_recovered",
                                        "subagent_id": subagent_id,
                                        "subtask_id": current["id"],
                                        "subtask_index": index,
                                    }
                                )
                            return current, trace

                def cancelled_child_result():
                    if not subagent_id:
                        return None
                    durable = subagent_store.get(subagent_id)
                    if durable["status"] != "cancelling":
                        return None
                    cancelled = subagent_store.finish_cancelled(subagent_id)
                    settle_dag("cancelled")
                    current["status"] = "cancelled"
                    current["result"] = cancelled["result"]
                    current["verification"] = cancelled["verification"]
                    if emitter:
                        emitter.emit(
                            {
                                "type": "subtask_cancelled",
                                "subtask_id": current["id"],
                                "subagent_id": subagent_id,
                                "subtask_index": index,
                            }
                        )
                    return current, trace

                async def pause_at_boundary() -> None:
                    if not subagent_id:
                        return
                    durable = subagent_store.get(subagent_id)
                    if durable["status"] != "pause_requested":
                        return
                    if not subagent_store.acknowledge_pause(subagent_id):
                        return
                    if emitter:
                        emitter.emit(
                            {
                                "type": "subtask_paused",
                                "subtask_id": current["id"],
                                "subagent_id": subagent_id,
                                "subtask_index": index,
                            }
                        )
                    await subagent_controls.wait_until_resumed(subagent_id)

                while True:
                    iteration += 1
                    child_model_selection = model_router.select(
                        task_type=current["task_type"],
                        collaboration_mode=state.get("collaboration_mode", "build"),
                        context_stats=bundle.stats.as_dict(),
                        active_goal=bool(active_goal),
                        iteration=iteration,
                        retry=bool(verification.get("retry")),
                        plan=plan,
                    ).to_dict()
                    child_model_selection["run_id"] = (
                        f"{run_context.run_id}:subagent:{subagent_id}"
                        if run_context is not None and subagent_id
                        else (run_context.run_id if run_context else "")
                    )
                    child_model_selection["task_type"] = current["task_type"]
                    child_model_selection["context_truncated"] = bool(
                        bundle.stats.as_dict().get("truncated")
                    )
                    if emitter:
                        emitter.emit(
                            {
                                "type": "model_selected",
                                "agent": current["agent"],
                                "subtask_id": current["id"],
                                **child_model_selection,
                            }
                        )
                    try:
                        await pause_at_boundary()
                    except asyncio.CancelledError:
                        cancelled = cancelled_child_result()
                        if cancelled is not None:
                            return cancelled
                        raise
                    if subagent_id:
                        instructions = subagent_store.consume_inbox(subagent_id)
                        if instructions:
                            directive += " 收件箱消息：" + "；".join(
                                (
                                    f"来自 {item.get('sender_subagent_id')}: "
                                    if item.get("sender_subagent_id") else ""
                                ) + str(item["payload"].get("text") or "")
                                for item in instructions
                            )
                        subagent_store.save_checkpoint(
                            subagent_id,
                            {
                                "phase": "before_agent_call",
                                "completed_iterations": iteration - 1,
                                "trace": trace[-20:],
                                "directive_suffix": directive[-4_000:],
                            },
                        )
                    try:
                        child_context_token = bind_subagent_context(
                            SubagentRuntimeContext(
                                parent_run_id=(run_context.run_id if run_context else state["thread_id"]),
                                thread_id=state["thread_id"],
                                sender_subagent_id=subagent_id,
                                authority=(
                                    subagent_store.get(subagent_id)["authority"]
                                    if subagent_id else {}
                                ),
                            )
                        )
                        try:
                            result = await agents[current["agent"]].arun(
                                current["request"],
                                current["task_type"],
                                bundle.long_term_memories,
                                bundle.recent_messages,
                                bundle.rendered,
                                state.get("attachments"),
                                directive,
                                run_context.progress_callback if run_context else None,
                                run_id=(
                                    f"{run_context.run_id}:subagent:{subagent_id}"
                                    if run_context is not None and subagent_id
                                    else (run_context.run_id if run_context else "")
                                ),
                                approval_broker=(
                                    run_context.approval_broker if run_context else None
                                ),
                                collaboration_mode=state.get("collaboration_mode", "build"),
                                task_permissions=state.get("task_permissions"),
                                task_permission_root_aliases=task_root_aliases,
                                model_selection=child_model_selection,
                            )
                        finally:
                            reset_subagent_context(child_context_token)
                    except asyncio.CancelledError:
                        cancelled = cancelled_child_result()
                        if cancelled is not None:
                            return cancelled
                        raise
                    except AgentRunCancelled:
                        raise
                    except Exception as exc:  # noqa: BLE001 - isolate sibling failures
                        result = {
                            "status": "error",
                            "agent": current["agent"],
                            "task_type": current["task_type"],
                            "mode": provider,
                            "tool_trace": [
                                {
                                    "name": "model_or_agent_runtime",
                                    "success": False,
                                    "summary": f"{type(exc).__name__}: {exc}"[:1000],
                                }
                            ],
                            "result": f"子任务执行未完成：{type(exc).__name__}",
                        }
                    try:
                        await pause_at_boundary()
                    except asyncio.CancelledError:
                        cancelled = cancelled_child_result()
                        if cancelled is not None:
                            return cancelled
                        raise
                    if subagent_id:
                        late_instructions = subagent_store.consume_inbox(subagent_id)
                        if late_instructions:
                            directive += (
                                f" 上轮有界结果：{str(result.get('result') or '')[:2000]}。"
                                " 补充指令："
                                + "；".join(
                                    str(item["payload"].get("text") or "")
                                    for item in late_instructions
                                )
                            )
                            continue
                    outcome = execution_outcome_from_result(result)
                    trace.append(
                        {
                            "iteration": iteration,
                            "agent": current["agent"],
                            "subtask_id": current["id"],
                            "subagent_id": subagent_id,
                            "tools": result.get("tool_trace", []),
                        }
                    )
                    verification = await verifier.verify(
                        plan,
                        verification_result(outcome),
                        iteration,
                    )
                    if subagent_id:
                        checkpoint_result = bounded_subtask_result(
                            verification_result(outcome)
                        )
                        subagent_store.save_checkpoint(
                            subagent_id,
                            {
                                "phase": "verified",
                                "completed_iterations": iteration,
                                "trace": trace[-20:],
                                "verification": verification,
                                "bounded_result": checkpoint_result,
                                "directive_suffix": directive[-4_000:],
                            },
                        )
                    if subagent_id:
                        subagent_store.add_message(
                            subagent_id,
                            direction="child_to_parent",
                            kind="progress",
                            payload={
                                "iteration": iteration,
                                "status": verification.get("status"),
                                "retry": bool(verification.get("retry")),
                            },
                        )
                    if not verification.get("retry"):
                        current["status"] = verification["status"]
                        current["result"] = bounded_subtask_result(
                            verification_result(outcome)
                        )
                        current["verification"] = {
                            **verification,
                            "iteration": iteration,
                        }
                        rerun_for_instruction = False
                        while subagent_id:
                            try:
                                await pause_at_boundary()
                            except asyncio.CancelledError:
                                cancelled = cancelled_child_result()
                                if cancelled is not None:
                                    return cancelled
                                raise
                            cancelled = cancelled_child_result()
                            if cancelled is not None:
                                return cancelled
                            try:
                                finished = (
                                    subagent_store.finish_if_no_pending_instructions(
                                        subagent_id,
                                        status=current["status"],
                                        result=current["result"],
                                        verification=current["verification"],
                                    )
                                )
                            except RuntimeError:
                                # A pause/cancel intent may win immediately before
                                # the atomic finish check. Re-read it at the boundary.
                                continue
                            if finished is None:
                                directive += (
                                    f" 上轮有界结果：{str(result.get('result') or '')[:2000]}。"
                                    " 请先处理刚收到的补充指令。"
                                )
                                rerun_for_instruction = True
                            else:
                                settle_dag(current["status"])
                            break
                        if rerun_for_instruction:
                            continue
                        break
                    directive += f" 上轮验证未通过：{verification['reason']}"

                if subagent_id:
                    subagent_store.add_message(
                        subagent_id,
                        direction="child_to_parent",
                        kind="result",
                        payload={
                            "result": current["result"],
                            "verification": current["verification"],
                        },
                    )
                if emitter:
                    emitter.emit(
                        {
                            "type": "subtask_finished",
                            "subtask_id": current["id"],
                            "subagent_id": subagent_id,
                            "subtask_index": index,
                            "status": current["status"],
                        }
                    )
                return current, trace

        async def execute(index: int, original: SubtaskState):
            subagent_id = original.get("subagent_id")
            should_emit = True
            if subagent_id:
                should_emit = subagent_store.get(subagent_id)["status"] not in {
                    "complete", "incomplete", "cancelled"
                }
            project = state.get("project_context", {})
            cwd = Path(project.get("project_path") or permission_workspace).resolve()
            child_run_id = (
                f"{run_context.run_id}:subagent:{subagent_id}"
                if run_context is not None and subagent_id
                else (run_context.run_id if run_context else state["thread_id"])
            )
            context = ""
            if should_emit:
                started = await capability_manager.hook_manager.run(
                    "SubagentStart",
                    AgentGraph._hook_payload(
                        "SubagentStart", state["thread_id"], child_run_id, cwd,
                        state.get("collaboration_mode", "build"),
                        agent_id=original.get("agent"),
                        agent_type=original.get("task_type"),
                        subagent_id=subagent_id,
                    ),
                    cwd=cwd,
                    matcher_value=str(original.get("agent") or ""),
                    session_id=state["thread_id"],
                )
                context, _stop = capability_manager.hook_manager.context(
                    started, "SubagentStart"
                )
            effective = dict(original)
            if context:
                effective["lifecycle_context"] = context
            try:
                return await execute_inner(index, effective)
            finally:
                if should_emit:
                    await capability_manager.hook_manager.run(
                        "SubagentStop",
                        AgentGraph._hook_payload(
                            "SubagentStop", state["thread_id"], child_run_id, cwd,
                            state.get("collaboration_mode", "build"),
                            agent_id=original.get("agent"),
                            agent_type=original.get("task_type"),
                            subagent_id=subagent_id,
                        ),
                        cwd=cwd,
                        matcher_value=str(original.get("agent") or ""),
                        session_id=state["thread_id"],
                    )

        subtasks = [dict(item) for item in state["subtasks"]]
        execution_trace = []
        processed_ids: set[str] = set()

        def dag_waiting(item: SubtaskState) -> bool:
            """True while the node's dependencies may still finish within this pass."""
            subagent_id = item.get("subagent_id")
            if not subagent_id:
                return False
            node = subagent_store.get_task_by_logical(
                state["thread_id"], str(item.get("id") or "")
            )
            return node is not None and node["status"] == "pending"

        while True:
            pending = [
                (index, item)
                for index, item in enumerate(subtasks)
                if item.get("subagent_id") not in processed_ids
            ]
            if not pending:
                parent_run_id = run_context.run_id if run_context else state["thread_id"]
                known = {item.get("subagent_id") for item in subtasks}
                dynamic = [
                    item
                    for item in reversed(subagent_store.list(parent_run_id=parent_run_id))
                    if item["subagent_id"] not in known
                ]
                if not dynamic:
                    break
                for child in dynamic:
                    subtasks.append(
                        {
                            "id": child["logical_id"],
                            "request": child["request"],
                            "task_type": child["task_type"],
                            "agent": child["agent"],
                            "status": child["status"],
                            "result": child["result"],
                            "verification": child["verification"],
                            "subagent_id": child["subagent_id"],
                        }
                    )
                    if emitter:
                        emitter.emit(
                            {
                                "type": "subtask_spawned",
                                "subagent_id": child["subagent_id"],
                                "subtask_id": child["logical_id"],
                                "request": child["request"],
                                "agent": child["agent"],
                            }
                        )
                continue
            runnable = [(index, item) for index, item in pending if not dag_waiting(item)]
            if not runnable:
                # Nothing still running can unblock the waiters this pass;
                # run them once so they settle with their current wait reason.
                runnable = pending
            completed = await asyncio.gather(
                *(execute(index, item) for index, item in runnable)
            )
            for (index, original), (updated, child_trace) in zip(
                runnable, completed, strict=True
            ):
                subtasks[index] = updated
                processed_ids.add(original.get("subagent_id"))
                execution_trace.extend(child_trace)
        last = subtasks[-1]
        if emitter:
            emitter.emit({"type": "node_finished", "node": "parallel_subtasks"})
        return {
            "subtasks": subtasks,
            "subtask_index": len(subtasks),
            "active_subtask": {
                "request": last["request"],
                "task_type": last["task_type"],
                "agent": last["agent"],
                "execution_plan": build_execution_plan(
                    last["request"], last["task_type"]
                ),
            },
            "execution_trace": execution_trace,
        }

    async def subtask_prepare_node(state: AgentState) -> AgentState:
        index = state["subtask_index"]
        subtask = state["subtasks"][index]
        run_context = current_run_context()
        emitter = run_context.event_emitter if run_context else None
        if emitter:
            emitter.emit({"type": "node_started", "node": "subtask_prepare"})
        active_plan = build_execution_plan(
            subtask["request"],
            subtask["task_type"],
        )
        subagent_id = subtask.get("subagent_id")
        if subagent_id:
            subagent_store.start(subagent_id)
            subagent_store.add_message(
                subagent_id,
                direction="parent_to_child",
                kind="request",
                payload={
                    "request": subtask["request"],
                    "execution_plan": active_plan,
                },
            )
        if emitter:
            emitter.emit(
                {
                    "type": "subtask_started",
                    "subtask_id": subtask["id"],
                    "subtask_index": index,
                    "agent": subtask["agent"],
                }
            )
            emitter.emit({"type": "node_finished", "node": "subtask_prepare"})
        return {
            "active_subtask": {
                "request": subtask["request"],
                "task_type": subtask["task_type"],
                "agent": subtask["agent"],
                "execution_plan": active_plan,
            },
            "iteration": 0,
            "verification": {},
            "final_result": {},
            "execution_outcome": {
                "status": "pending",
                "evidence": [],
                "draft": "",
                "tool_trace": [],
            },
            "execution_metadata": {},
            "final_response": {},
        }

    async def run_specialist(state: AgentState) -> AgentState:
        active = state.get("active_subtask")
        selected = active["agent"] if active else state["selected_agent"]
        request = active["request"] if active else state["user_input"]
        task_type = active["task_type"] if active else state["task_type"]
        guidance_documents = []
        project_context = state.get("project_context", {})
        if project_context.get("project_path"):
            project_root = project_context["project_path"]
            relative_path = project_context.get("relative_path") or "."
            guidance_documents = guidance_loader.load(
                project_root,
                Path(project_root) / relative_path,
            )
        guidance_rendered = guidance_loader.render(guidance_documents)
        active_goal = goal_store.unfinished(state["thread_id"]) or {}
        memory_scope = project_memory_scope(project_context)
        bundle = context_engine.assemble(
            thread_id=state["thread_id"],
            query=request,
            agent=selected,
            task_type=task_type,
            incoming_messages=state["incoming_messages"],
            project_guidance=guidance_rendered,
            project_guidance_sources=[item.path for item in guidance_documents],
            memory_namespace=(
                f"project:{memory_scope['project_id']}"
                if memory_scope["project_id"]
                else "global"
            ),
            goal=active_goal,
        )
        iteration = int(state.get("iteration", 0)) + 1
        run_context = current_run_context()
        emitter = run_context.event_emitter if run_context else None
        if emitter:
            emitter.emit({"type": "node_started", "node": selected})
        callback = run_context.progress_callback if run_context is not None else None
        _safe_emit(
            callback,
            {
                "type": "iteration_started",
                "iteration": iteration,
                "agent": selected,
            },
        )
        previous_verification = state.get("verification") or {}
        plan = active["execution_plan"] if active else state["execution_plan"]
        model_selection = model_router.select(
            task_type=task_type,
            collaboration_mode=state.get("collaboration_mode", "build"),
            context_stats=bundle.stats.as_dict(),
            active_goal=bool(active_goal),
            iteration=iteration,
            retry=bool(previous_verification.get("retry")),
            plan=plan,
        ).to_dict()
        model_selection["run_id"] = run_context.run_id if run_context else ""
        model_selection["task_type"] = task_type
        model_selection["context_truncated"] = bool(bundle.stats.as_dict().get("truncated"))
        if emitter:
            emitter.emit({"type": "model_selected", "agent": selected, **model_selection})
        directive = (
            f"执行计划：{'；'.join(plan['steps'])}。"
            "直接推进低风险、已授权操作，不要把可执行步骤推回给用户。"
            "删除、任意命令、外部写操作等高风险动作必须经过运行时审批；"
            "审批被拒绝时换安全路径或说明阻塞，不得反复请求同一操作。"
        )
        lifecycle_context = str(state.get("lifecycle_context") or "").strip()
        if lifecycle_context:
            directive += " 生命周期 Hook 提供的开发者上下文：" + lifecycle_context
        if state.get("collaboration_mode") == "plan":
            directive += (
                " 当前为 Plan 模式：只调查、分析并形成可执行计划；"
                "不得写文件、执行命令、删除内容或进行外部写操作。"
            )
        directive += ProjectCatalog.render_context(state.get("project_context", {}))
        if previous_verification.get("retry"):
            directive += f" 上轮验证未通过：{previous_verification['reason']}"
        try:
            task_root_aliases = []
            source_project = project_context.get("source_project_path")
            active_project = project_context.get("project_path")
            if (
                project_context.get("worktree_id")
                and source_project
                and active_project
                and Path(source_project).resolve() != Path(active_project).resolve()
            ):
                task_root_aliases.append((str(source_project), str(active_project)))
            parent_run_id = run_context.run_id if run_context is not None else state["thread_id"]
            authority = {
                "inherit_parent_approval": True,
                "project_context": state.get("project_context", {}),
                "collaboration_mode": state.get("collaboration_mode", "build"),
                "task_permissions": state.get("task_permissions", {}),
                "allowed_agents": sorted(capabilities),
                "max_concurrency": settings.subagent_max_concurrency,
            }
            specialist_context_token = bind_subagent_context(
                SubagentRuntimeContext(
                    parent_run_id=parent_run_id,
                    thread_id=state["thread_id"],
                    sender_subagent_id=(
                        state["subtasks"][state["subtask_index"]].get("subagent_id")
                        if active and state.get("subtasks") else None
                    ),
                    authority=authority,
                )
            )
            try:
                result = await agents[selected].arun(
                    request,
                    task_type,
                    bundle.long_term_memories,
                    bundle.recent_messages,
                    bundle.rendered,
                    state.get("attachments"),
                    directive,
                    callback,
                    run_id=parent_run_id,
                    approval_broker=(
                        run_context.approval_broker if run_context is not None else None
                    ),
                    collaboration_mode=state.get("collaboration_mode", "build"),
                    task_permissions=state.get("task_permissions"),
                    task_permission_root_aliases=task_root_aliases,
                    model_selection=model_selection,
                )
            finally:
                reset_subagent_context(specialist_context_token)
        except AgentRunCancelled:
            raise
        except Exception as exc:  # noqa: BLE001 - autonomous retry boundary
            result = {
                "status": "error",
                "agent": selected,
                "role": getattr(agents[selected], "role", selected),
                "task_type": task_type,
                "mode": provider,
                "request": request,
                "memory_hits": len(bundle.long_term_memories),
                "tool_trace": [
                    {
                        "name": "model_or_agent_runtime",
                        "success": False,
                        "duration_ms": 0,
                        "summary": f"{type(exc).__name__}: {exc}"[:1000],
                    }
                ],
                "result": (f"执行未完成：{type(exc).__name__}。知知已自动重试并保留失败证据。"),
            }
        result["route_reason"] = state["route_reason"]
        result["context_stats"] = bundle.stats.as_dict()
        result["model_selection"] = model_selection
        result["project_guidance"] = [
            {"path": item.path, "truncated": item.truncated}
            for item in guidance_documents
        ]
        if result.get("model_fallback"):
            _safe_emit(
                callback,
                {"type": "model_provider_fallback", **result["model_fallback"]},
            )
        outcome = execution_outcome_from_result(result)
        metadata = {
            key: value
            for key, value in result.items()
            if key not in {"status", "result", "evidence", "tool_trace"}
        }
        node_result = {
            "memory_context": bundle.long_term_memories,
            "context_stats": bundle.stats.as_dict(),
            "goal": active_goal,
            "execution_outcome": outcome,
            "execution_metadata": metadata,
            "iteration": iteration,
            "execution_trace": [
                *state.get("execution_trace", []),
                {
                    "iteration": iteration,
                    "agent": selected,
                    "subtask_id": (
                        state["subtasks"][state["subtask_index"]]["id"]
                        if len(state.get("subtasks", [])) > 1
                        else None
                    ),
                    "tools": result.get("tool_trace", []),
                },
            ],
        }
        if emitter:
            emitter.emit({"type": "node_finished", "node": selected})
        return node_result

    async def verifier_node(state: AgentState) -> AgentState:
        run_context = current_run_context()
        emitter = run_context.event_emitter if run_context else None
        if emitter:
            emitter.emit({"type": "node_started", "node": "verifier"})
        active = state.get("active_subtask")
        verification = await verifier.verify(
            active["execution_plan"] if active else state["execution_plan"],
            verification_result(state["execution_outcome"]),
            state["iteration"],
            decision_model=(
                model
                if (state.get("execution_metadata", {}).get("model_selection") or {}).get(
                    "protected"
                )
                else decision_model
            ),
        )
        if emitter:
            emitter.emit(
                {
                    "type": "verification_completed",
                    "iteration": state["iteration"],
                    **verification,
                }
            )
            emitter.emit({"type": "node_finished", "node": "verifier"})
        return {"verification": verification}

    async def collect_dynamic_subtasks_node(state: AgentState) -> AgentState:
        """Attach children spawned by a single specialist before final synthesis."""
        run_context = current_run_context()
        parent_run_id = run_context.run_id if run_context else state["thread_id"]
        dynamic = [
            item
            for item in reversed(subagent_store.list(parent_run_id=parent_run_id))
            if item["spawn_kind"] == "dynamic"
        ]
        if not dynamic:
            return {}
        main = {
            "id": "parent-specialist-result",
            "request": state["user_input"],
            "task_type": state["task_type"],
            "agent": state["selected_agent"],
            "status": state["verification"]["status"],
            "result": bounded_subtask_result(
                verification_result(state["execution_outcome"])
            ),
            "verification": dict(state["verification"]),
        }
        subtasks = [main]
        for child in dynamic:
            subtasks.append(
                {
                    "id": child["logical_id"],
                    "request": child["request"],
                    "task_type": child["task_type"],
                    "agent": child["agent"],
                    "status": child["status"],
                    "result": child["result"],
                    "verification": child["verification"],
                    "subagent_id": child["subagent_id"],
                }
            )
        return {"subtasks": subtasks, "subtask_index": 0}

    async def subtask_advance_node(state: AgentState) -> AgentState:
        run_context = current_run_context()
        emitter = run_context.event_emitter if run_context else None
        if emitter:
            emitter.emit({"type": "node_started", "node": "subtask_advance"})
        index = state["subtask_index"]
        subtasks = [dict(item) for item in state["subtasks"]]
        current = dict(subtasks[index])
        current["status"] = state["verification"]["status"]
        current["result"] = bounded_subtask_result(
            verification_result(state["execution_outcome"])
        )
        current["verification"] = dict(state["verification"])
        current["verification"]["iteration"] = state["iteration"]
        subagent_id = current.get("subagent_id")
        if subagent_id:
            subagent_store.add_message(
                subagent_id,
                direction="child_to_parent",
                kind="result",
                payload={
                    "result": current["result"],
                    "verification": current["verification"],
                },
            )
            subagent_store.finish(
                subagent_id,
                status=current["status"],
                result=current["result"],
                verification=current["verification"],
            )
        subtasks[index] = current
        if emitter:
            emitter.emit(
                {
                    "type": "subtask_finished",
                    "subtask_id": current["id"],
                    "subtask_index": index,
                    "status": current["status"],
                }
            )
            emitter.emit({"type": "node_finished", "node": "subtask_advance"})
        return {
            "subtasks": subtasks,
            "subtask_index": index + 1,
        }

    async def synthesize_evidence_node(state: AgentState) -> AgentState:
        run_context = current_run_context()
        emitter = run_context.event_emitter if run_context else None
        if emitter:
            emitter.emit({"type": "node_started", "node": "synthesize_evidence"})
        result = synthesize_subtask_results(state["subtasks"])
        result["tool_trace"] = [
            evidence for item in result["evidence"] for evidence in item["tool_evidence"]
        ]
        incomplete = result["status"] == "incomplete"
        verification = {
            "status": "incomplete" if incomplete else "complete",
            "reason": (
                "至少一个子任务未完成，已在结果中明确披露"
                if incomplete
                else "所有独立子任务均已完成"
            ),
            "retry": False,
            "verification_mode": "subtask_aggregate",
        }
        try:
            usage.record(
                provider,
                "synthesizer",
                success=True,
                duration_ms=0,
            )
        except Exception as exc:  # noqa: BLE001 - observability cannot break synthesis
            if emitter:
                emitter.emit(
                    {
                        "type": "usage_record_failed",
                        "kind": "synthesizer",
                        "error_type": type(exc).__name__,
                    }
                )
        if emitter:
            emitter.emit(
                {
                    "type": "subtasks_synthesized",
                    "count": len(state["subtasks"]),
                    "status": verification["status"],
                }
            )
            emitter.emit({"type": "node_finished", "node": "synthesize_evidence"})
        return {
            "execution_outcome": execution_outcome_from_result(result),
            "execution_metadata": {
                "agent": state["selected_agent"],
                "role": getattr(agents[state["selected_agent"]], "role", ""),
                "task_type": state["task_type"],
                "mode": provider,
                "request": state["user_input"],
                "subtasks": result["subtasks"],
            },
            "verification": verification,
            "iteration": sum(
                int(item.get("verification", {}).get("iteration", 1)) for item in state["subtasks"]
            ),
        }

    async def final_response_node(state: AgentState) -> AgentState:
        run_context = current_run_context()
        emitter = run_context.event_emitter if run_context else None
        if emitter:
            emitter.emit({"type": "node_started", "node": "final_response"})
        run_id = run_context.run_id if run_context else state["thread_id"]
        message_id = str(uuid5(NAMESPACE_URL, f"bigbox:{run_id}:assistant"))
        if emitter:
            emitter.emit(
                {
                    "type": "assistant_message_started",
                    "message_id": message_id,
                    "agent": state["selected_agent"],
                }
            )

        def emit_delta(delta: str) -> None:
            if emitter:
                emitter.emit(
                    {
                        "type": "assistant_delta",
                        "message_id": message_id,
                        "delta": delta,
                    }
                )

        message, response_mode = await final_response_composer.stream(
            request=state["user_input"],
            task_type=state["task_type"],
            outcome=state["execution_outcome"],
            verification=state["verification"],
            on_delta=emit_delta,
            model_selection=state.get("execution_metadata", {}).get("model_selection"),
        )
        content = extract_text_content(message.content)
        response: FinalResponseState = {
            "message_id": message_id,
            "content": content,
        }
        if emitter:
            emitter.emit(
                {
                    "type": "assistant_message_finished",
                    "message_id": message_id,
                }
            )
            emitter.emit({"type": "node_finished", "node": "final_response"})
        result = {
            **state.get("execution_metadata", {}),
            "status": state["execution_outcome"]["status"],
            "evidence": state["execution_outcome"]["evidence"],
            "tool_trace": state["execution_outcome"]["tool_trace"],
            "result": content,
            "final_response_mode": response_mode,
            "collaboration_mode": state.get("collaboration_mode", "build"),
        }
        return {"final_response": response, "final_result": result}

    async def finalize_node(state: AgentState) -> AgentState:
        run_context = current_run_context()
        emitter = run_context.event_emitter if run_context else None
        if emitter:
            emitter.emit({"type": "node_started", "node": "finalize"})
        result = dict(state["final_result"])
        verification = state["verification"]
        if verification["status"] == "incomplete":
            result["status"] = "incomplete"
        result["execution_plan"] = state["execution_plan"]
        result["execution_trace"] = state.get("execution_trace", [])
        result["verification"] = verification
        result["iterations"] = state["iteration"]
        if emitter:
            emitter.emit({"type": "node_finished", "node": "finalize"})
            emitter.emit(
                {
                    "type": "run_summary",
                    "agent": state["selected_agent"],
                    "status": result.get("status"),
                    "iterations": state["iteration"],
                    "verification_status": verification.get("status"),
                }
            )
        return {"final_result": result}

    builder = StateGraph(AgentState)
    builder.add_node("lifecycle_gate", lifecycle_gate_node)
    builder.add_node("manager", manager_node)
    builder.add_node("router", router_node)
    builder.add_node("planner", planner_node)
    builder.add_node("decompose", decompose_node)
    builder.add_node("parallel_subtasks", parallel_subtasks_node)
    builder.add_node("collect_dynamic_subtasks", collect_dynamic_subtasks_node)
    builder.add_node("subtask_prepare", subtask_prepare_node)
    for agent_name in agents:
        builder.add_node(agent_name, run_specialist)
    builder.add_node("verifier", verifier_node)
    builder.add_node("subtask_advance", subtask_advance_node)
    builder.add_node("synthesize_evidence", synthesize_evidence_node)
    builder.add_node("final_response", final_response_node)
    builder.add_node("finalize", finalize_node)

    builder.add_edge(START, "lifecycle_gate")
    builder.add_conditional_edges(
        "lifecycle_gate",
        lambda state: "finalize" if state.get("lifecycle_stop_reason") else "manager",
        {"finalize": "finalize", "manager": "manager"},
    )
    builder.add_edge("manager", "router")
    builder.add_edge("router", "planner")
    builder.add_edge("planner", "decompose")
    builder.add_conditional_edges(
        "decompose",
        lambda state: (
            "parallel_subtasks"
            if len(state.get("subtasks", [])) > 1
            else state["selected_agent"]
        ),
        {
            "parallel_subtasks": "parallel_subtasks",
            **{agent_name: agent_name for agent_name in agents},
        },
    )
    builder.add_edge("parallel_subtasks", "synthesize_evidence")
    builder.add_conditional_edges(
        "subtask_prepare",
        lambda state: state["active_subtask"]["agent"],
        {agent_name: agent_name for agent_name in agents},
    )
    for agent_name in agents:
        builder.add_edge(agent_name, "verifier")
    builder.add_conditional_edges(
        "verifier",
        lambda state: (
            (
                state["active_subtask"]["agent"]
                if state.get("active_subtask")
                else state["selected_agent"]
            )
            if state["verification"].get("retry")
            else (
                "subtask_advance"
                if len(state.get("subtasks", [])) > 1
                else "collect_dynamic_subtasks"
            )
        ),
        {
            **{agent_name: agent_name for agent_name in agents},
            "subtask_advance": "subtask_advance",
            "collect_dynamic_subtasks": "collect_dynamic_subtasks",
        },
    )
    builder.add_conditional_edges(
        "collect_dynamic_subtasks",
        lambda state: (
            "parallel_subtasks"
            if len(state.get("subtasks", [])) > 1
            else "final_response"
        ),
        {
            "parallel_subtasks": "parallel_subtasks",
            "final_response": "final_response",
        },
    )
    builder.add_conditional_edges(
        "subtask_advance",
        lambda state: (
            "subtask_prepare"
            if state["subtask_index"] < len(state["subtasks"])
            else "synthesize_evidence"
        ),
        {
            "subtask_prepare": "subtask_prepare",
            "synthesize_evidence": "synthesize_evidence",
        },
    )
    builder.add_edge("synthesize_evidence", "final_response")
    builder.add_edge("final_response", "finalize")
    builder.add_edge("finalize", END)

    approval_store = ApprovalStore(settings.bigbox_memory_dir / "approvals.sqlite")
    approval_store.recover_orphaned()
    return AgentGraph(
        graph=None,
        graph_builder=builder,
        memory=memory,
        context_engine=context_engine,
        capabilities=capabilities,
        usage=usage,
        approval_broker=ApprovalBroker(
            timeout_seconds=settings.approval_timeout_seconds,
            mode=settings.approval_mode,
            store=approval_store,
            org_gate=OrgApprovalGate(
                capability_manager.org_approvals,
                host_id=capability_manager.org_host_id,
                project_key_resolver=lambda: capability_manager._active_project_key(
                    permission_workspace
                ),
            ),
        ),
        approval_store=approval_store,
        checkpoints=checkpoint_runtime,
        action_ledger=action_ledger,
        goal_store=goal_store,
        goal_auditor=goal_auditor,
        subagent_store=subagent_store,
        subagent_controls=subagent_controls,
        worktree_manager=worktree_manager,
        interaction_evidence=interaction_evidence,
        driver_manager=driver_manager,
        interaction_sessions=interaction_sessions,
        provider_circuits=provider_circuits,
        provider_circuit_keys=provider_circuit_keys,
        guidance_loader=guidance_loader,
        checkpoint_retention_days=settings.checkpoint_retention_days,
        checkpoint_keep_runs_per_thread=settings.checkpoint_keep_runs_per_thread,
        goal_continuation_delay_seconds=settings.goal_continuation_delay_seconds,
        subagent_max_per_run=settings.subagent_max_per_run,
        tool_output_store=tool_output_store,
        tool_output_retention_days=settings.tool_output_retention_days,
        summarizer=summarizer,
        memory_shutdown_timeout_seconds=settings.mempalace_shutdown_timeout_seconds,
        permission_workspace=permission_workspace,
        permission_roots=permission_roots,
        permission_policy=permissions,
        hook_manager=capability_manager.hook_manager,
        mcp_bridge=mcp_bridge,
    )

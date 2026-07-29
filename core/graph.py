"""Autonomous LangGraph workflow with planning, execution and verification."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from threading import Event, Lock, Thread
from typing import Any, TypedDict
from uuid import NAMESPACE_URL, uuid4, uuid5

from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from agents import CreativeAgent, KnowledgeAgent, ManagerAgent, WorkAgent
from capabilities.manager import CapabilityManager
from config.settings import Settings, get_settings
from context.engine import ContextEngine
from context.session_store import SessionStore
from context.summarizer import SessionSummarizer
from core.agent import AgentProtocol, create_chat_model, extract_text_content
from core.execution.action_ledger import ActionLedger
from core.execution.cancellation import (
    AgentRunCancelled,
    bind_cancellation,
    raise_if_cancelled,
    reset_cancellation,
)
from core.execution.checkpoints import CheckpointRuntime
from core.execution.final_response import FinalResponseComposer
from core.execution.outcomes import (
    ExecutionOutcome,
    FinalResponseState,
    execution_outcome_from_result,
    verification_result,
)
from core.execution.tool_output_store import ToolOutputStore
from core.execution.verifier import AdaptiveVerifier
from core.observability import (
    RunContext,
    RunEventEmitter,
    bind_run_context,
    current_run_context,
    reset_run_context,
)
from core.projects import ProjectCatalog
from core.routing import AdaptiveRouter
from core.routing.orchestrator import (
    SubtaskState,
    bounded_subtask_result,
    decompose_independent_subtasks,
    synthesize_subtask_results,
)
from core.routing.planner import AdaptivePlanner
from core.safety.approval import ApprovalBroker
from core.safety.autonomy import build_execution_plan
from core.structured import create_decision_model
from memory.memory import MemoryManager
from memory.mempalace import build_memory_manager
from tools.defaults import build_agent_tools, build_workspace_tools
from tools.mcp_bridge import MCPBridge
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
    subtasks: list[SubtaskState]
    subtask_index: int
    active_subtask: ActiveSubtaskState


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
    checkpoints: CheckpointRuntime
    action_ledger: ActionLedger
    checkpoint_retention_days: int
    checkpoint_keep_runs_per_thread: int
    tool_output_store: ToolOutputStore
    tool_output_retention_days: int
    summarizer: SessionSummarizer
    memory_shutdown_timeout_seconds: float
    mcp_bridge: MCPBridge | None = None
    summary_scheduler: Callable[[str], None] | None = None
    checkpoint_maintenance_done: bool = False
    tool_output_maintenance_done: bool = False
    tool_output_maintenance_error: str = ""
    summary_schedule_error: str = ""
    _sync_loop: asyncio.AbstractEventLoop | None = None
    _sync_thread: Thread | None = None
    _sync_lock: Lock = field(default_factory=Lock)

    async def astart(self) -> None:
        """Start durable collaborators and perform bounded maintenance once."""
        self.memory.start()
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
    ) -> AgentState:
        """Run one request asynchronously and persist its conversation record."""
        effective_run_id = run_id or uuid4().hex
        checkpoint_thread_id = f"{thread_id}:{effective_run_id}"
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
        cancellation_token = bind_cancellation(cancellation_event)
        emitter = RunEventEmitter(effective_run_id, progress_callback)
        context_token = bind_run_context(
            RunContext(
                run_id=effective_run_id,
                conversation_thread_id=thread_id,
                checkpoint_thread_id=checkpoint_thread_id,
                event_emitter=emitter,
                approval_broker=approval_broker or self.approval_broker,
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
                    "subtasks": [],
                    "subtask_index": 0,
                }
            )
            state: AgentState = await self.graph.ainvoke(
                initial_state,
                config=config,
            )
        except asyncio.CancelledError as exc:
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
        )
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


def build_graph(
    settings: Settings | None = None,
    *,
    capability_manager: CapabilityManager | None = None,
) -> AgentGraph:
    """Create and compile the v0.1 multi-Agent workflow."""
    settings = settings or get_settings()
    capability_manager = capability_manager or CapabilityManager(
        runtime_workspace=settings.resolved_agent_workspace
    )
    model = create_chat_model(settings)
    decision_model = create_decision_model(settings)
    usage = UsageManager(settings.usage_log_path)
    provider = settings.active_provider
    router = AdaptiveRouter(
        mode=settings.router_mode,
        decision_model=decision_model,
        confidence_floor=settings.router_confidence_floor,
        timeout_seconds=settings.decision_timeout_seconds,
        usage=usage,
        usage_provider=provider,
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
        if settings.enable_mcp_tools
        else None
    )
    mcp_tools = mcp_bridge.start() if mcp_bridge is not None else []
    skill_tools = build_skill_tools(capability_manager)
    agent_tools = [
        *build_agent_tools(
            settings,
            tool_output_store=tool_output_store,
        ),
        *skill_tools,
        *mcp_tools,
    ]
    workspace_tools = build_workspace_tools(
        settings,
        capability_manager=capability_manager,
    )
    permissions = capability_manager.snapshot()["permissions"]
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
    final_response_composer = FinalResponseComposer(model, provider, usage)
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
        model,
        provider,
        usage,
    )
    checkpoint_runtime = CheckpointRuntime(
        settings.bigbox_memory_dir / "checkpoints.sqlite",
        enabled=settings.checkpoint_enabled,
    )
    action_ledger = ActionLedger(
        settings.bigbox_memory_dir / "actions.sqlite",
        enabled=settings.action_ledger_enabled,
    )
    action_ledger.reconcile_interrupted()
    for agent in agents.values():
        agent.action_ledger = action_ledger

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
                        }
                        for item in subtasks
                    ],
                }
            )
            emitter.emit({"type": "node_finished", "node": "decompose"})
        return {"subtasks": subtasks, "subtask_index": 0}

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
        bundle = context_engine.assemble(
            thread_id=state["thread_id"],
            query=request,
            agent=selected,
            task_type=task_type,
            incoming_messages=state["incoming_messages"],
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
        directive = (
            f"执行计划：{'；'.join(plan['steps'])}。"
            "直接推进低风险、已授权操作，不要把可执行步骤推回给用户。"
            "删除、任意命令、外部写操作等高风险动作必须经过运行时审批；"
            "审批被拒绝时换安全路径或说明阻塞，不得反复请求同一操作。"
        )
        directive += ProjectCatalog.render_context(state.get("project_context", {}))
        if previous_verification.get("retry"):
            directive += f" 上轮验证未通过：{previous_verification['reason']}"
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
                run_id=run_context.run_id if run_context is not None else "",
                approval_broker=(run_context.approval_broker if run_context is not None else None),
            )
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
        outcome = execution_outcome_from_result(result)
        metadata = {
            key: value
            for key, value in result.items()
            if key not in {"status", "result", "evidence", "tool_trace"}
        }
        node_result = {
            "memory_context": bundle.long_term_memories,
            "context_stats": bundle.stats.as_dict(),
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
    builder.add_node("manager", manager_node)
    builder.add_node("router", router_node)
    builder.add_node("planner", planner_node)
    builder.add_node("decompose", decompose_node)
    builder.add_node("subtask_prepare", subtask_prepare_node)
    for agent_name in agents:
        builder.add_node(agent_name, run_specialist)
    builder.add_node("verifier", verifier_node)
    builder.add_node("subtask_advance", subtask_advance_node)
    builder.add_node("synthesize_evidence", synthesize_evidence_node)
    builder.add_node("final_response", final_response_node)
    builder.add_node("finalize", finalize_node)

    builder.add_edge(START, "manager")
    builder.add_edge("manager", "router")
    builder.add_edge("router", "planner")
    builder.add_edge("planner", "decompose")
    builder.add_conditional_edges(
        "decompose",
        lambda state: (
            "subtask_prepare" if len(state.get("subtasks", [])) > 1 else state["selected_agent"]
        ),
        {
            "subtask_prepare": "subtask_prepare",
            **{agent_name: agent_name for agent_name in agents},
        },
    )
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
                else "final_response"
            )
        ),
        {
            **{agent_name: agent_name for agent_name in agents},
            "subtask_advance": "subtask_advance",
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
        ),
        checkpoints=checkpoint_runtime,
        action_ledger=action_ledger,
        checkpoint_retention_days=settings.checkpoint_retention_days,
        checkpoint_keep_runs_per_thread=settings.checkpoint_keep_runs_per_thread,
        tool_output_store=tool_output_store,
        tool_output_retention_days=settings.tool_output_retention_days,
        summarizer=summarizer,
        memory_shutdown_timeout_seconds=settings.mempalace_shutdown_timeout_seconds,
        mcp_bridge=mcp_bridge,
    )

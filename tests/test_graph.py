import asyncio
from pathlib import Path
from threading import Event

import pytest

from capabilities.manager import CapabilityManager
from capabilities.task_permissions import empty_task_permission_policy
from config.settings import Settings
from core import graph as graph_module
from core.agent import BaseAgent
from core.cancellation import AgentRunCancelled
from core.graph import build_graph
from core.observability import current_run_context
from tools.registry import ToolRegistry
from tools.risk import ToolRisk


def test_user_skill_tools_are_shared_by_every_agent_and_thread(
    monkeypatch,
    tmp_path: Path,
):
    registry = ToolRegistry()

    def fetch_wechat_article(url: str) -> str:
        """Return a deterministic test article."""
        return url

    tool = registry.register_function(
        fetch_wechat_article,
        name="fetch_wechat_article",
        description="Fetch a WeChat article",
        risk=ToolRisk("read", "Read a WeChat article", "never"),
    )
    monkeypatch.setattr(
        graph_module,
        "build_skill_tools",
        lambda _manager: [tool],
    )
    settings = Settings(
        _env_file=None,
        llm_provider="local",
        bigbox_memory_dir=tmp_path / "data",
    )
    manager = CapabilityManager(
        tmp_path / "capabilities.json",
        skill_roots=[tmp_path / "skills"],
        runtime_workspace=tmp_path,
    )

    runtime = build_graph(settings, capability_manager=manager)
    try:
        for agent_name in (
            "manager_agent",
            "knowledge_agent",
            "creative_agent",
            "work_agent",
        ):
            assert "fetch_wechat_article" in runtime.capabilities[agent_name]
        assert (
            runtime.context_engine.sessions.load("session-a")["thread_id"]
            == "session-a"
        )
        assert (
            runtime.context_engine.sessions.load("session-b")["thread_id"]
            == "session-b"
        )
    finally:
        runtime.shutdown()


def test_graph_runs_manager_router_and_creative_agent(tmp_path: Path):
    runtime = build_graph(
        Settings(
            _env_file=None,
            openai_api_key=None,
            qwen_api_key=None,
            llm_provider="local",
            bigbox_memory_dir=tmp_path / "data",
        )
    )

    state = runtime.invoke("帮我制定一个AI创业计划")

    assert state["manager_result"]["status"] == "accepted"
    assert state["task_type"] == "writing"
    assert state["selected_agent"] == "creative_agent"
    assert state["final_result"]["status"] == "success"
    assert state["final_result"]["mode"] == "local"
    assert state["final_result"]["memory_hits"] == 0
    assert state["execution_plan"]["steps"]
    assert state["verification"]["status"] == "complete"
    assert state["final_result"]["iterations"] == 1
    assert state["final_result"]["execution_trace"][0]["agent"] == "creative_agent"
    assert (tmp_path / "data" / "conversations.jsonl").exists()


def test_graph_applies_project_guidance_and_returns_provenance(
    monkeypatch,
    tmp_path: Path,
):
    project = tmp_path / "project"
    nested = project / "src"
    nested.mkdir(parents=True)
    instruction = project / "AGENTS.md"
    instruction.write_text("PROJECT_SENTINEL: run focused tests", encoding="utf-8")
    observed = {}

    async def capture(self, request, task_type, *args, **kwargs):
        observed["context"] = args[2]
        return {
            "status": "success",
            "agent": self.name,
            "role": self.role,
            "task_type": task_type,
            "mode": "local",
            "request": request,
            "memory_hits": 0,
            "tool_trace": [],
            "result": "done",
        }

    monkeypatch.setattr(BaseAgent, "arun", capture)
    runtime = build_graph(
        Settings(
            _env_file=None,
            llm_provider="local",
            bigbox_memory_dir=tmp_path / "data",
        )
    )
    try:
        state = runtime.invoke(
            "检查项目",
            project_context={
                "project_name": "project",
                "project_path": str(project),
                "relative_path": "src",
                "selected_files": [],
            },
        )
    finally:
        runtime.shutdown()

    assert "PROJECT_SENTINEL" in observed["context"]
    assert state["final_result"]["project_guidance"] == [
        {"path": str(instruction.resolve()), "truncated": False}
    ]
    assert state["context_stats"]["provenance"]["project_guidance"] == [
        str(instruction.resolve())
    ]


def test_graph_carries_goal_across_turn_and_records_run_without_auto_completion(
    monkeypatch,
    tmp_path: Path,
):
    observed = {}

    async def capture(self, request, task_type, *args, **kwargs):
        observed["context"] = args[2]
        return {
            "status": "success",
            "agent": self.name,
            "role": self.role,
            "task_type": task_type,
            "mode": "local",
            "request": request,
            "memory_hits": 0,
            "tool_trace": [],
            "result": "完成本轮，但尚未证明整个目标完成",
        }

    monkeypatch.setattr(BaseAgent, "arun", capture)
    runtime = build_graph(
        Settings(
            _env_file=None,
            llm_provider="local",
            bigbox_memory_dir=tmp_path / "data",
        )
    )
    runtime.goal_store.create("goal-thread", "完成整个迁移")
    try:
        state = runtime.invoke("继续", thread_id="goal-thread", run_id="goal-run-1")
        persisted = runtime.goal_store.unfinished("goal-thread")
    finally:
        runtime.shutdown()

    assert "完成整个迁移" in observed["context"]
    assert state["goal"]["status"] == "active"
    assert persisted["last_run_id"] == "goal-run-1"
    assert persisted["last_run_status"] == "success"


def test_graph_only_blocks_goal_after_three_matching_incomplete_turns(
    monkeypatch,
    tmp_path: Path,
):
    async def incomplete(self, request, task_type, *args, **kwargs):
        return {
            "status": "error",
            "agent": self.name,
            "role": self.role,
            "task_type": task_type,
            "mode": "local",
            "request": request,
            "memory_hits": 0,
            "tool_trace": [{"name": "provider", "success": False}],
            "result": "需要外部凭证",
        }

    monkeypatch.setattr(BaseAgent, "arun", incomplete)
    runtime = build_graph(
        Settings(
            _env_file=None,
            llm_provider="local",
            bigbox_memory_dir=tmp_path / "data",
        )
    )
    runtime.goal_store.create("blocked-goal", "完成需要凭证的任务")
    try:
        states = [
            runtime.invoke(
                "继续",
                thread_id="blocked-goal",
                run_id=f"blocked-run-{index}",
            )
            for index in range(1, 4)
        ]
    finally:
        runtime.shutdown()

    assert [state["goal"]["status"] for state in states] == [
        "active", "active", "blocked"
    ]


def test_graph_persists_traceable_subagent_lifecycle(monkeypatch, tmp_path: Path):
    concurrency = {"active": 0, "maximum": 0}
    inherited: list[dict] = []

    async def complete(self, request, task_type, *args, **kwargs):
        inherited.append(kwargs)
        concurrency["active"] += 1
        concurrency["maximum"] = max(concurrency["maximum"], concurrency["active"])
        await asyncio.sleep(0.05)
        concurrency["active"] -= 1
        return {
            "status": "success",
            "agent": self.name,
            "role": self.role,
            "task_type": task_type,
            "mode": "local",
            "request": request,
            "memory_hits": 0,
            "tool_trace": [],
            "result": f"done: {request}",
        }

    monkeypatch.setattr(BaseAgent, "arun", complete)
    runtime = build_graph(
        Settings(
            _env_file=None,
            llm_provider="local",
            bigbox_memory_dir=tmp_path / "data",
        )
    )
    try:
        state = runtime.invoke(
            "写一篇产品文章，同时分析 Python 代码风险",
            thread_id="subagent-thread",
            run_id="subagent-run",
            collaboration_mode="plan",
            task_permissions=empty_task_permission_policy(),
        )
        children = runtime.subagent_store.list(thread_id="subagent-thread")
        messages = runtime.subagent_store.messages(children[0]["subagent_id"])
    finally:
        runtime.shutdown()

    assert len(children) == 2
    assert {child["status"] for child in children} == {"complete"}
    assert all(child["parent_run_id"] == "subagent-run" for child in children)
    assert all(child["authority"]["inherit_parent_approval"] for child in children)
    assert all(child["authority"]["collaboration_mode"] == "plan" for child in children)
    assert all(child["authority"]["task_permissions"]["revision"] for child in children)
    assert all(call["collaboration_mode"] == "plan" for call in inherited)
    assert all(call["task_permissions"]["revision"] for call in inherited)
    assert all(call["task_permission_root_aliases"] == [] for call in inherited)
    assert concurrency["maximum"] == 2
    assert [message["kind"] for message in messages] == [
        "request",
        "progress",
        "result",
    ]
    assert all(item.get("subagent_id") for item in state["final_result"]["subtasks"])


def test_cancelling_one_parallel_subagent_keeps_sibling_and_parent_alive(
    monkeypatch,
    tmp_path: Path,
):
    slow_started = asyncio.Event()

    async def controlled(self, request, task_type, *args, **kwargs):
        if "产品文章" in request:
            slow_started.set()
            await asyncio.Event().wait()
        await asyncio.sleep(0.05)
        return {
            "status": "success",
            "agent": self.name,
            "role": self.role,
            "task_type": task_type,
            "mode": "local",
            "request": request,
            "memory_hits": 0,
            "tool_trace": [],
            "result": f"done: {request}",
        }

    monkeypatch.setattr(BaseAgent, "arun", controlled)

    async def exercise():
        runtime = build_graph(
            Settings(
                _env_file=None,
                llm_provider="local",
                bigbox_memory_dir=tmp_path / "data",
            )
        )
        task = asyncio.create_task(
            runtime.ainvoke(
                "写一篇产品文章，同时分析 Python 代码风险",
                thread_id="cancel-child-thread",
                run_id="cancel-child-run",
            )
        )
        await asyncio.wait_for(slow_started.wait(), timeout=2)
        children = runtime.subagent_store.list(thread_id="cancel-child-thread")
        target = next(item for item in children if "产品文章" in item["request"])
        assert runtime.subagent_store.request_cancel(target["subagent_id"])[
            "status"
        ] == "cancelling"
        assert runtime.subagent_controls.cancel(target["subagent_id"]) is True
        state = await asyncio.wait_for(task, timeout=3)
        finished = runtime.subagent_store.list(thread_id="cancel-child-thread")
        await runtime.ashutdown()
        return state, finished

    state, children = asyncio.run(exercise())
    assert {item["status"] for item in children} == {"cancelled", "complete"}
    assert state["final_result"]["status"] == "incomplete"
    assert {item["status"] for item in state["final_result"]["subtasks"]} == {
        "cancelled",
        "complete",
    }


def test_parallel_subagent_consumes_message_after_pause_resume(
    monkeypatch,
    tmp_path: Path,
):
    first_started = asyncio.Event()
    release_first = asyncio.Event()
    target_calls = 0

    async def controlled(self, request, task_type, *args, **kwargs):
        nonlocal target_calls
        if "产品文章" in request:
            target_calls += 1
            if target_calls == 1:
                first_started.set()
                await release_first.wait()
        return {
            "status": "success",
            "agent": self.name,
            "role": self.role,
            "task_type": task_type,
            "mode": "local",
            "request": request,
            "memory_hits": 0,
            "tool_trace": [],
            "result": f"done {target_calls}: {request}",
        }

    monkeypatch.setattr(BaseAgent, "arun", controlled)

    async def exercise():
        runtime = build_graph(
            Settings(
                _env_file=None,
                llm_provider="local",
                bigbox_memory_dir=tmp_path / "data",
            )
        )
        task = asyncio.create_task(
            runtime.ainvoke(
                "写一篇产品文章，同时分析 Python 代码风险",
                thread_id="pause-child-thread",
                run_id="pause-child-run",
            )
        )
        await asyncio.wait_for(first_started.wait(), timeout=2)
        children = runtime.subagent_store.list(thread_id="pause-child-thread")
        target = next(item for item in children if "产品文章" in item["request"])
        runtime.subagent_store.add_instruction(target["subagent_id"], "补充风险清单")
        assert runtime.subagent_store.request_pause(target["subagent_id"])[
            "status"
        ] == "pause_requested"
        assert runtime.subagent_controls.pause(target["subagent_id"]) is True
        release_first.set()
        for _ in range(100):
            if runtime.subagent_store.get(target["subagent_id"])["status"] == "paused":
                break
            await asyncio.sleep(0.01)
        assert runtime.subagent_store.get(target["subagent_id"])["status"] == "paused"
        assert task.done() is False
        assert runtime.subagent_store.resume(target["subagent_id"])["status"] == "running"
        assert runtime.subagent_controls.resume(target["subagent_id"]) is True
        state = await asyncio.wait_for(task, timeout=3)
        messages = runtime.subagent_store.messages(target["subagent_id"])
        await runtime.ashutdown()
        return state, messages

    state, messages = asyncio.run(exercise())
    assert target_calls == 2
    instruction = next(item for item in messages if item["kind"] == "instruction")
    assert instruction["consumed_at"]
    assert state["final_result"]["status"] == "success"


def test_graph_emits_route_decision_before_run_summary(tmp_path: Path):
    events = []
    runtime = build_graph(
        Settings(
            _env_file=None,
            openai_api_key=None,
            qwen_api_key=None,
            llm_provider="local",
            bigbox_memory_dir=tmp_path / "data",
        )
    )

    runtime.invoke("帮我制定一个AI创业计划", progress_callback=events.append)

    event_types = [event["type"] for event in events]
    route_index = event_types.index("route_decided")
    summary_index = event_types.index("run_summary")
    assert route_index < summary_index
    assert events[route_index]["agent"]
    assert events[route_index]["reason"]
    assert [event["sequence"] for event in events] == list(range(1, len(events) + 1))
    assert all(event["schema_version"] == 1 for event in events)
    assert all(event["run_id"] for event in events)
    assert all(event["timestamp"] for event in events)


def test_graph_uses_fast_model_for_eligible_turn_and_emits_evidence(
    monkeypatch,
    tmp_path: Path,
):
    class Model:
        def __init__(self, name, content):
            self.model_name = name
            self.content = content
            self.calls = 0

        def bind_tools(self, _tools):
            return self

        async def ainvoke(self, _messages):
            self.calls += 1
            return type(
                "Response",
                (),
                {
                    "content": self.content,
                    "tool_calls": [],
                    "response_metadata": {},
                    "usage_metadata": {},
                },
            )()

    primary = Model("qwen3.8-max", "primary response")
    fast = Model("qwen3.6-flash", "fast response")
    monkeypatch.setattr(
        graph_module,
        "create_chat_model_candidates",
        lambda _settings: [("qwen", primary)],
    )
    monkeypatch.setattr(graph_module, "create_fast_chat_model", lambda _settings: fast)
    monkeypatch.setattr(graph_module, "create_decision_model", lambda _settings: None)
    monkeypatch.setattr(
        graph_module,
        "protect_model",
        lambda model, *_args, **_kwargs: model,
    )
    events = []
    runtime = build_graph(
        Settings(
            _env_file=None,
            llm_provider="qwen",
            qwen_api_key="test-key",
            model_routing_mode="balanced",
            bigbox_memory_dir=tmp_path / "data",
            usage_log_path=tmp_path / "usage.jsonl",
        )
    )

    try:
        state = runtime.invoke("你好", progress_callback=events.append, run_id="route-run")
    finally:
        runtime.shutdown()

    selection = state["final_result"]["model_selection"]
    assert state["final_result"]["result"] == "fast response"
    assert selection["tier"] == "fast"
    assert selection["model"] == "qwen3.6-flash"
    assert fast.calls == 1
    assert primary.calls == 0
    selected_event = next(event for event in events if event["type"] == "model_selected")
    assert selected_event["tier"] == "fast"
    assert selected_event["run_id"] == "route-run"


def test_summary_scheduler_failure_does_not_fail_main_response(tmp_path: Path):
    runtime = build_graph(
        Settings(
            _env_file=None,
            llm_provider="local",
            bigbox_memory_dir=tmp_path / "data",
        )
    )

    def fail_schedule(_thread_id):
        raise RuntimeError("background unavailable")

    runtime.summary_scheduler = fail_schedule
    try:
        state = runtime.invoke("我刚刚到家", thread_id="summary-failure")
    finally:
        runtime.shutdown()

    assert state["final_result"]["status"] == "success"
    assert runtime.summary_schedule_error == "RuntimeError"


def test_retry_draft_is_never_emitted_as_an_assistant_answer(
    monkeypatch,
    tmp_path: Path,
):
    calls = 0
    events = []

    async def retry_then_complete(self, request, task_type, *args, **kwargs):
        nonlocal calls
        calls += 1
        failed = calls == 1
        return {
            "status": "error" if failed else "success",
            "agent": self.name,
            "role": self.role,
            "task_type": task_type,
            "mode": "qwen",
            "request": request,
            "memory_hits": 0,
            "tool_trace": [
                {
                    "name": "write_workspace_file",
                    "success": not failed,
                    "summary": "failed" if failed else "written",
                }
            ],
            "result": "不可见的失败草稿" if failed else "已经修复并验证",
        }

    monkeypatch.setattr(BaseAgent, "arun", retry_then_complete)
    runtime = build_graph(
        Settings(
            _env_file=None,
            llm_provider="local",
            bigbox_memory_dir=tmp_path / "data",
        )
    )
    try:
        state = runtime.invoke(
            "修复 Python bug",
            run_id="verified-answer",
            progress_callback=events.append,
        )
    finally:
        runtime.shutdown()

    deltas = [event for event in events if event["type"] == "assistant_delta"]
    assert calls == 2
    assert len(deltas) == 1
    assert deltas[0]["delta"] == "已经修复并验证"
    assert "不可见的失败草稿" not in str(events)
    assert state["execution_outcome"]["draft"] == "已经修复并验证"
    assert state["final_response"]["content"] == "已经修复并验证"
    assert state["final_response"]["message_id"] == deltas[0]["message_id"]


def test_runtime_only_approval_context_does_not_enter_graph_state(tmp_path):
    runtime = build_graph(
        Settings(
            _env_file=None,
            llm_provider="local",
            bigbox_memory_dir=tmp_path / "data",
        )
    )

    state = runtime.invoke("分析计划", run_id="run-context-test")

    assert "approval_broker" not in state
    assert "run_id" not in state
    assert current_run_context() is None


def test_follow_up_keeps_previous_task_route(tmp_path: Path):
    runtime = build_graph(
        Settings(
            _env_file=None,
            llm_provider="local",
            bigbox_memory_dir=tmp_path / "data",
        )
    )

    state = runtime.invoke(
        "继续",
        recent_context=[
            {"role": "user", "content": "帮我写一个产品介绍"},
            {"role": "assistant", "content": "这是第一版介绍"},
        ],
    )

    assert state["task_type"] == "writing"
    assert state["selected_agent"] == "creative_agent"


def test_capability_and_codex_requests_route_to_manager_by_default(tmp_path: Path):
    runtime = build_graph(
        Settings(
            _env_file=None,
            llm_provider="local",
            bigbox_memory_dir=tmp_path / "data",
        )
    )

    state = runtime.invoke(
        "我这里仍然没有 Codex、代码执行和文件操作接口",
        thread_id="capabilities",
    )

    assert state["task_type"] == "coding"
    assert state["selected_agent"] == "manager_agent"
    assert "write_workspace_file" in runtime.capabilities["manager_agent"]


def test_persistent_conversation_behavior_change_routes_to_manager_by_default(tmp_path: Path):
    runtime = build_graph(
        Settings(
            _env_file=None,
            llm_provider="local",
            bigbox_memory_dir=tmp_path / "data",
        )
    )

    state = runtime.invoke(
        "按照这篇文章调整一下我们的对话的AI味，还有各种输出文字都要注意",
        thread_id="persistent-behavior",
    )

    assert state["task_type"] == "coding"
    assert state["selected_agent"] == "manager_agent"


def test_permission_policy_can_route_coding_back_to_work_agent(tmp_path: Path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    capability_manager = CapabilityManager(
        tmp_path / "capabilities.json",
        skill_roots=[],
        runtime_workspace=workspace,
    )
    capability_manager.update_permissions(
        {
            "roots": [str(workspace)],
            "command_mode": "controlled",
            "manager_access": False,
            "execution_owner": "work",
        }
    )
    runtime = build_graph(
        Settings(
            _env_file=None,
            llm_provider="local",
            agent_workspace=workspace,
            bigbox_memory_dir=tmp_path / "data",
        ),
        capability_manager=capability_manager,
    )

    state = runtime.invoke("修改项目文件", thread_id="work-owner")

    assert state["task_type"] == "coding"
    assert state["selected_agent"] == "work_agent"


def test_manager_execution_still_respects_plan_read_only_mode(tmp_path: Path):
    runtime = build_graph(
        Settings(
            _env_file=None,
            llm_provider="local",
            bigbox_memory_dir=tmp_path / "data",
        )
    )

    state = runtime.invoke(
        "修改项目文件",
        thread_id="manager-plan",
        collaboration_mode="plan",
    )

    assert state["selected_agent"] == "manager_agent"
    assert state["collaboration_mode"] == "plan"
    assert "write_workspace_file" in runtime.capabilities["manager_agent"]
    assert all(not item["tools"] for item in state["execution_trace"])


def test_general_conversation_routes_to_manager_agent(tmp_path: Path):
    runtime = build_graph(
        Settings(
            _env_file=None,
            llm_provider="local",
            bigbox_memory_dir=tmp_path / "data",
        )
    )

    state = runtime.invoke("我刚刚到家")

    assert state["task_type"] == "conversation"
    assert state["selected_agent"] == "manager_agent"


def test_runtime_failure_is_retried_and_returns_incomplete(monkeypatch, tmp_path):
    class FailingModel:
        def __init__(self):
            self.calls = 0

        def bind_tools(self, _tools):
            return self

        def invoke(self, _messages):
            self.calls += 1
            raise RuntimeError("provider unavailable")

    model = FailingModel()
    monkeypatch.setattr(
        graph_module,
        "create_chat_model_candidates",
        lambda _settings: [("qwen", model)],
    )
    monkeypatch.setattr(graph_module, "create_decision_model", lambda _settings: None)
    runtime = build_graph(
        Settings(
            _env_file=None,
            llm_provider="qwen",
            qwen_api_key="test-key",
            bigbox_memory_dir=tmp_path / "data",
            usage_log_path=tmp_path / "usage.jsonl",
        )
    )

    state = runtime.invoke("我刚刚到家")

    assert model.calls == 3
    assert len((tmp_path / "usage.jsonl").read_text(encoding="utf-8").splitlines()) == 3
    assert state["iteration"] == 3
    assert state["verification"]["status"] == "incomplete"
    assert state["final_result"]["status"] == "incomplete"


def test_graph_honors_a_pre_cancelled_run(tmp_path):
    runtime = build_graph(
        Settings(
            _env_file=None,
            llm_provider="local",
            bigbox_memory_dir=tmp_path / "data",
        )
    )
    cancellation = Event()
    cancellation.set()

    with pytest.raises(AgentRunCancelled):
        runtime.invoke("执行任务", cancellation_event=cancellation)


def test_async_runs_isolate_runtime_context(monkeypatch, tmp_path):
    observed = {}

    async def capture(self, request, task_type, *args, **kwargs):
        await asyncio.sleep(0)
        context = current_run_context()
        observed[request] = (
            context.run_id,
            context.conversation_thread_id,
            context.checkpoint_thread_id,
        )
        return {
            "status": "success",
            "agent": self.name,
            "role": self.role,
            "task_type": task_type,
            "mode": "local",
            "request": request,
            "memory_hits": 0,
            "tool_trace": [],
            "result": request,
        }

    monkeypatch.setattr(BaseAgent, "arun", capture)
    runtime = build_graph(
        Settings(
            _env_file=None,
            llm_provider="local",
            bigbox_memory_dir=tmp_path / "data",
        )
    )

    async def run_both():
        states = await asyncio.gather(
            runtime.ainvoke("请求A", thread_id="thread-a", run_id="run-a"),
            runtime.ainvoke("请求B", thread_id="thread-b", run_id="run-b"),
        )
        await runtime.ashutdown()
        return states

    states = asyncio.run(run_both())

    assert observed == {
        "请求A": ("run-a", "thread-a", "thread-a:run-a"),
        "请求B": ("run-b", "thread-b", "thread-b:run-b"),
    }
    assert all("progress_callback" not in state for state in states)
    assert current_run_context() is None


def test_async_run_state_is_fresh_and_cancellation_does_not_cross_runs(tmp_path):
    runtime = build_graph(
        Settings(
            _env_file=None,
            llm_provider="local",
            bigbox_memory_dir=tmp_path / "data",
        )
    )
    cancelled = Event()
    cancelled.set()

    async def run_both():
        results = await asyncio.gather(
            runtime.ainvoke(
                "停止这个任务",
                thread_id="same-thread",
                run_id="cancelled-run",
                cancellation_event=cancelled,
            ),
            runtime.ainvoke(
                "我刚刚到家",
                thread_id="same-thread",
                run_id="healthy-run",
            ),
            return_exceptions=True,
        )
        await runtime.ashutdown()
        return results

    cancelled_result, healthy_state = asyncio.run(run_both())

    assert isinstance(cancelled_result, AgentRunCancelled)
    assert healthy_state["verification"]["status"] == "complete"
    assert healthy_state["iteration"] == 1
    assert healthy_state["execution_trace"][0]["iteration"] == 1


def test_recoverable_run_rejects_task_permission_revision_change(tmp_path):
    runtime = build_graph(
        Settings(
            _env_file=None,
            llm_provider="local",
            bigbox_memory_dir=tmp_path / "data",
        )
    )

    async def exercise():
        first_policy = {"denied_paths": ["private/**"]}
        await runtime.ainvoke(
            "检查权限",
            thread_id="permission-resume",
            run_id="permission-run",
            task_permissions=first_policy,
        )
        await runtime.checkpoints.record_run(
            checkpoint_thread_id="permission-resume:permission-run",
            conversation_thread_id="permission-resume",
            run_id="permission-run",
            status="recoverable",
        )
        with pytest.raises(ValueError, match="task permissions cannot change"):
            await runtime.ainvoke(
                "检查权限",
                thread_id="permission-resume",
                run_id="permission-run",
                task_permissions={"denied_paths": ["other/**"]},
            )
        await runtime.ashutdown()

    asyncio.run(exercise())


def test_graph_persists_value_free_permission_decisions(monkeypatch, tmp_path):
    async def capture_denial(self, request, task_type, *args, **kwargs):
        return {
            "status": "success",
            "agent": self.name,
            "role": self.role,
            "task_type": task_type,
            "mode": "local",
            "request": request,
            "memory_hits": 0,
            "tool_trace": [
                {
                    "name": "read_workspace_file",
                    "success": False,
                    "duration_ms": 0,
                    "summary": "PermissionRuleDenied",
                    "permission_decision": {
                        "code": "path_denied",
                        "scope": "task",
                        "category": "path",
                        "operation": "read",
                        "rule_sha256": "a" * 64,
                    },
                    "permission_events": [
                        {
                            "event_id": f"permission_{'b' * 32}",
                            "run_sha256": "c" * 64,
                            "occurred_at": 100.0,
                            "tool": "read_workspace_file",
                            "code": "path_denied",
                            "scope": "task",
                            "category": "path",
                            "operation": "read",
                            "rule_sha256": "a" * 64,
                            "outcome": "blocked",
                            "raw_rule": "private/**",
                        }
                    ],
                }
            ],
            "result": "已安全拦截",
        }

    monkeypatch.setattr(BaseAgent, "arun", capture_denial)
    runtime = build_graph(
        Settings(
            _env_file=None,
            llm_provider="local",
            bigbox_memory_dir=tmp_path / "data",
        )
    )
    try:
        runtime.invoke("读取受限文件", thread_id="persist-permission-decision")
        state = runtime.context_engine.sessions.load(
            "persist-permission-decision"
        )["state"]
    finally:
        runtime.shutdown()

    assert state["permission_decisions"] == [
        {
            "tool": "read_workspace_file",
            "code": "path_denied",
            "scope": "task",
            "category": "path",
            "operation": "read",
            "rule_sha256": "a" * 64,
        }
    ]
    assert "private" not in str(state["permission_decisions"])
    assert state["permission_events"] == [
        {
            "event_id": f"permission_{'b' * 32}",
            "run_sha256": "c" * 64,
            "occurred_at": 100.0,
            "tool": "read_workspace_file",
            "code": "path_denied",
            "scope": "task",
            "category": "path",
            "operation": "read",
            "rule_sha256": "a" * 64,
            "outcome": "blocked",
        }
    ]
    assert "raw_rule" not in str(state["permission_events"])


def test_graph_sync_wrapper_rejects_running_event_loop(tmp_path):
    runtime = build_graph(
        Settings(
            _env_file=None,
            llm_provider="local",
            bigbox_memory_dir=tmp_path / "data",
        )
    )

    async def misuse_sync_api():
        with pytest.raises(RuntimeError, match="await runtime.ainvoke"):
            runtime.invoke("不要这样调用")

    asyncio.run(misuse_sync_api())


def test_graph_events_match_final_route_and_plan_and_ignore_observer_errors(tmp_path):
    events = []

    def observer(event):
        events.append(event)
        if event["type"] == "node_started":
            raise RuntimeError("observer failure")

    runtime = build_graph(
        Settings(
            _env_file=None,
            llm_provider="local",
            bigbox_memory_dir=tmp_path / "data",
        )
    )

    state = runtime.invoke("写一个产品计划", progress_callback=observer)

    route = next(event for event in events if event["type"] == "route_decided")
    plan = next(event for event in events if event["type"] == "plan_ready")
    assert route["task_type"] == state["task_type"]
    assert route["agent"] == state["selected_agent"]
    assert route["reason"] == state["route_reason"]
    assert plan["plan"] == state["execution_plan"]


def test_concurrent_runs_have_independent_event_sequences(tmp_path):
    runtime = build_graph(
        Settings(
            _env_file=None,
            llm_provider="local",
            bigbox_memory_dir=tmp_path / "data",
        )
    )
    events_a = []
    events_b = []

    async def run_both():
        await asyncio.gather(
            runtime.ainvoke(
                "请求A",
                run_id="event-a",
                progress_callback=events_a.append,
            ),
            runtime.ainvoke(
                "请求B",
                run_id="event-b",
                progress_callback=events_b.append,
            ),
        )
        await runtime.ashutdown()

    asyncio.run(run_both())

    for run_id, events in (("event-a", events_a), ("event-b", events_b)):
        assert {event["run_id"] for event in events} == {run_id}
        assert [event["sequence"] for event in events] == list(range(1, len(events) + 1))

import asyncio
from pathlib import Path
from threading import Event

import pytest

from config.settings import Settings
from capabilities.manager import CapabilityManager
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


def test_capability_and_codex_requests_route_to_work_agent(tmp_path: Path):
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
    assert state["selected_agent"] == "work_agent"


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
    monkeypatch.setattr(graph_module, "create_chat_model", lambda _settings: model)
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

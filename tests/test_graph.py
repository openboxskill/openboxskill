from pathlib import Path
from threading import Event

import pytest

from config.settings import Settings
from core import graph as graph_module
from core.cancellation import AgentRunCancelled
from core.graph import build_graph
from core.observability import current_run_context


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

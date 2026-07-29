"""Exercise sequential multi-deliverable execution through the real graph."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from config.settings import Settings
from core import graph as graph_module
from core.agent import BaseAgent
from core.graph import build_graph
from core.router import LLMRouteDecision


def _result(self, request, task_type, *, denied=False):
    return {
        "status": "success",
        "agent": self.name,
        "role": self.role,
        "task_type": task_type,
        "mode": "qwen" if denied else "local",
        "request": request,
        "run_id": "test",
        "memory_hits": 0,
        "tool_trace": (
            [
                {
                    "name": "delete_workspace_path",
                    "success": False,
                    "approval": "denied",
                    "summary": "blocked",
                }
            ]
            if denied
            else []
        ),
        "result": f"完成：{request}",
    }


def test_independent_deliverables_run_sequentially_and_checkpoint_index(
    monkeypatch,
    tmp_path,
):
    calls = []
    events = []

    async def fake_arun(self, request, task_type, *args, **kwargs):
        calls.append((request, task_type, self.name))
        await asyncio.sleep(0)
        return _result(self, request, task_type)

    monkeypatch.setattr(BaseAgent, "arun", fake_arun)
    runtime = build_graph(
        Settings(
            _env_file=None,
            llm_provider="local",
            bigbox_memory_dir=tmp_path / "data",
            usage_log_path=tmp_path / "usage.jsonl",
        )
    )
    try:
        state = runtime.invoke(
            "写一篇产品文章，同时分析 Python 代码风险",
            thread_id="multi",
            run_id="run",
            progress_callback=events.append,
        )
        loop = runtime._sync_loop
        item = asyncio.run_coroutine_threadsafe(
            runtime.checkpoints.saver.aget_tuple({"configurable": {"thread_id": "multi:run"}}),
            loop,
        ).result()

        assert [item[1] for item in calls] == ["writing", "coding"]
        assert len(state["subtasks"]) == 2
        assert state["subtask_index"] == 2
        assert state["active_subtask"]["agent"] == "work_agent"
        assert not {
            "active_request",
            "active_task_type",
            "active_agent",
            "active_execution_plan",
        }.intersection(state)
        assert state["final_result"]["status"] == "success"
        assert len(state["final_result"]["evidence"]) == 2
        assert item.checkpoint["channel_values"]["subtask_index"] == 2
        lifecycle = [
            (event["type"], event.get("subtask_index"))
            for event in events
            if event["type"] in {"subtask_started", "subtask_finished"}
        ]
        assert lifecycle == [
            ("subtask_started", 0),
            ("subtask_finished", 0),
            ("subtask_started", 1),
            ("subtask_finished", 1),
        ]
        assert any(event["type"] == "subtasks_synthesized" for event in events)
        usage = [
            json.loads(line)
            for line in (tmp_path / "usage.jsonl").read_text(encoding="utf-8").splitlines()
        ]
        assert any(event["kind"] == "synthesizer" for event in usage)
    finally:
        runtime.shutdown()


def test_single_task_path_still_executes_one_specialist(monkeypatch, tmp_path):
    calls = []

    async def fake_arun(self, request, task_type, *args, **kwargs):
        calls.append(request)
        return _result(self, request, task_type)

    monkeypatch.setattr(BaseAgent, "arun", fake_arun)
    runtime = build_graph(
        Settings(
            _env_file=None,
            llm_provider="local",
            bigbox_memory_dir=tmp_path / "data",
        )
    )
    try:
        state = runtime.invoke("分析项目风险")
        assert calls == ["分析项目风险"]
        assert state["subtasks"] == []
        assert "subtasks" not in state["final_result"]
    finally:
        runtime.shutdown()


def test_incomplete_subtask_is_disclosed_without_extra_synthesis_agent(
    monkeypatch,
    tmp_path,
):
    calls = []

    async def fake_arun(self, request, task_type, *args, **kwargs):
        calls.append(request)
        return _result(self, request, task_type, denied=len(calls) == 2)

    monkeypatch.setattr(BaseAgent, "arun", fake_arun)
    runtime = build_graph(
        Settings(
            _env_file=None,
            llm_provider="local",
            bigbox_memory_dir=tmp_path / "data",
        )
    )
    try:
        state = runtime.invoke("写一篇产品文章，同时分析 Python 代码风险")
        assert len(calls) == 2
        assert state["final_result"]["status"] == "incomplete"
        assert "[incomplete]" in state["final_result"]["result"]
        assert state["subtasks"][1]["verification"]["status"] == "incomplete"
    finally:
        runtime.shutdown()


def test_synthesis_failure_resumes_without_repeating_completed_subtasks(
    monkeypatch,
    tmp_path,
):
    calls = []

    async def fake_arun(self, request, task_type, *args, **kwargs):
        calls.append(request)
        return _result(self, request, task_type)

    original_synthesize = graph_module.synthesize_subtask_results
    fail_once = True

    def crashing_synthesize(subtasks):
        nonlocal fail_once
        if fail_once:
            fail_once = False
            raise RuntimeError("synthesis crashed")
        return original_synthesize(subtasks)

    monkeypatch.setattr(BaseAgent, "arun", fake_arun)
    monkeypatch.setattr(
        graph_module,
        "synthesize_subtask_results",
        crashing_synthesize,
    )
    runtime = build_graph(
        Settings(
            _env_file=None,
            llm_provider="local",
            bigbox_memory_dir=tmp_path / "data",
        )
    )
    try:
        with pytest.raises(RuntimeError, match="synthesis crashed"):
            runtime.invoke(
                "写一篇产品文章，同时分析 Python 代码风险",
                thread_id="resume-multi",
                run_id="run",
            )
        assert len(calls) == 2

        state = runtime.invoke(
            "写一篇产品文章，同时分析 Python 代码风险",
            thread_id="resume-multi",
            run_id="run",
        )
        assert len(calls) == 2
        assert state["final_result"]["status"] == "success"
        assert state["subtask_index"] == 2
    finally:
        runtime.shutdown()


def test_simple_online_request_adds_only_router_shadow_decision(
    monkeypatch,
    tmp_path,
):
    schemas = []

    class Runnable:
        async def ainvoke(self, _messages):
            return {
                "raw": SimpleNamespace(usage_metadata={"input_tokens": 2, "output_tokens": 1}),
                "parsed": LLMRouteDecision(
                    task_type="conversation",
                    confidence=0.9,
                    reason="普通对话",
                ),
                "parsing_error": None,
            }

    class DecisionModel:
        def with_structured_output(self, schema, *, include_raw=False, **_kwargs):
            schemas.append(schema)
            assert include_raw is True
            return Runnable()

    monkeypatch.setattr(graph_module, "create_chat_model", lambda _settings: None)
    monkeypatch.setattr(
        graph_module,
        "create_decision_model",
        lambda _settings: DecisionModel(),
    )
    usage_path = tmp_path / "usage.jsonl"
    runtime = build_graph(
        Settings(
            _env_file=None,
            llm_provider="qwen",
            qwen_api_key="test-key",
            bigbox_memory_dir=tmp_path / "data",
            usage_log_path=usage_path,
        )
    )
    try:
        state = runtime.invoke("你好")
        events = [json.loads(line) for line in usage_path.read_text(encoding="utf-8").splitlines()]

        assert state["route_observation"]["configured_mode"] == "shadow"
        assert [event["kind"] for event in events] == ["router_decision"]
        assert schemas == [LLMRouteDecision]
    finally:
        runtime.shutdown()

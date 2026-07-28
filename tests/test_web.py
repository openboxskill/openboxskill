import asyncio
import base64
import json
import sys
import threading
import time
from pathlib import Path

from ag_ui.core import RunAgentInput
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage
from starlette.requests import Request

from capabilities.manager import CapabilityManager
from config.settings import Settings
from core.approval import ApprovalRequest
from core.final_response import FinalResponseComposer
from core.graph import AgentGraph
from web.app import create_app


def make_client(tmp_path):
    settings = Settings(
        _env_file=None,
        llm_provider="local",
        memory_backend="local",
        bigbox_memory_dir=tmp_path / "data",
    )
    skill_root = tmp_path / "skills"
    skill = skill_root / "demo"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        "---\nname: Demo\ndescription: Demo skill\n---\n",
        encoding="utf-8",
    )
    capabilities = CapabilityManager(
        tmp_path / "capabilities.json",
        skill_roots=[skill_root],
    )
    return TestClient(
        create_app(
            settings,
            env_path=tmp_path / ".env",
            capability_manager=capabilities,
        )
    )


def _sse_events(text):
    return [
        json.loads(line.removeprefix("data: "))
        for line in text.splitlines()
        if line.startswith("data: ")
    ]


def test_web_console_and_status(tmp_path):
    with make_client(tmp_path) as client:
        page = client.get("/")
        status = client.get("/api/status")

    assert page.status_code == 200
    assert "BIGBOX" in page.text
    assert status.json()["provider"] == "local"
    assert status.json()["memory"] == "local"
    assert status.json()["memory_details"]["status"] == "ready"
    assert status.json()["workspace"]
    assert "qwen_api_key" not in status.text


def test_chat_runs_graph_and_history_records_it(tmp_path):
    with make_client(tmp_path) as client:
        response = client.post(
            "/api/chat",
            json={"message": "帮我制定一个AI创业计划"},
        )
        history = client.get("/api/history")

    assert response.status_code == 200
    assert response.json()["routing"]["selected_agent"] == "creative_agent"
    assert response.json()["output"]["status"] == "success"
    assert history.json()["count"] == 1
    assert history.json()["items"][0]["user_input"] == "帮我制定一个AI创业计划"


def test_history_lists_each_thread_once_with_its_latest_turn(tmp_path):
    with make_client(tmp_path) as client:
        client.post(
            "/api/chat",
            json={"message": "第一条手机消息", "thread_id": "remote-mobile"},
        )
        client.post(
            "/api/chat",
            json={"message": "第二条手机消息", "thread_id": "remote-mobile"},
        )
        history = client.get("/api/history")

    assert history.json()["count"] == 1
    assert history.json()["items"][0]["thread_id"] == "remote-mobile"
    assert history.json()["items"][0]["user_input"] == "第二条手机消息"
    assert history.json()["items"][0]["source"] == "mobile"
    assert history.json()["items"][0]["message_count"] == 4


def test_chat_rejects_empty_input(tmp_path):
    with make_client(tmp_path) as client:
        response = client.post("/api/chat", json={"message": ""})

    assert response.status_code == 422


def test_stop_unknown_run_returns_not_found(tmp_path):
    with make_client(tmp_path) as client:
        response = client.post("/api/runs/not-running/stop")

    assert response.status_code == 404


def _start_pending_approval(client, approval_id, run_id):
    broker = client.app.state.container.runtime.approval_broker
    now = time.time()
    request = ApprovalRequest(
        approval_id=approval_id,
        run_id=run_id,
        tool_call_id=f"tool-{approval_id}",
        tool_name="write_workspace_file",
        risk_level="write",
        summary="修改测试文件",
        arguments_preview={"path": "test.txt"},
        created_at=now,
        expires_at=now + 30,
    )
    decisions = []
    thread = threading.Thread(
        target=lambda: decisions.append(broker.request(request, timeout_seconds=30)),
    )
    thread.start()
    deadline = time.monotonic() + 1
    while not broker.pending(run_id) and time.monotonic() < deadline:
        time.sleep(0.005)
    return broker, thread, decisions


def test_approval_api_enforces_ownership_and_conflicts(tmp_path):
    with make_client(tmp_path) as client:
        _broker, thread, decisions = _start_pending_approval(
            client,
            "approval-web-1",
            "run-owner",
        )

        pending = client.get("/api/approvals", params={"run_id": "run-owner"})
        other = client.get("/api/approvals", params={"run_id": "other-run"})
        wrong_owner = client.post(
            "/api/runs/other-run/approvals/approval-web-1",
            json={"approved": True},
        )
        approved = client.post(
            "/api/runs/run-owner/approvals/approval-web-1",
            json={"approved": True},
        )
        repeated = client.post(
            "/api/runs/run-owner/approvals/approval-web-1",
            json={"approved": True},
        )
        conflict = client.post(
            "/api/runs/run-owner/approvals/approval-web-1",
            json={"approved": False},
        )
        thread.join(timeout=1)

    assert pending.status_code == 200
    assert pending.json()["count"] == 1
    assert pending.json()["pending"][0]["run_id"] == "run-owner"
    assert pending.json()["persistence"] == "process_only"
    assert other.json()["count"] == 0
    assert wrong_owner.status_code == 404
    assert approved.status_code == 200
    assert repeated.json()["status"] == "unchanged"
    assert conflict.status_code == 409
    assert decisions == ["approved"]


def test_stop_run_cancels_pending_approval(tmp_path):
    with make_client(tmp_path) as client:
        _broker, thread, decisions = _start_pending_approval(
            client,
            "approval-stop-1",
            "run-stop",
        )
        cancellation = threading.Event()
        with client.app.state.active_runs_lock:
            client.app.state.active_runs["run-stop"] = cancellation

        response = client.post("/api/runs/run-stop/stop")
        thread.join(timeout=1)

    assert response.status_code == 200
    assert cancellation.is_set()
    assert decisions == ["cancelled"]


def test_project_tree_api_exposes_authorized_runtime_project(tmp_path):
    with make_client(tmp_path) as client:
        projects = client.get("/api/projects")
        current = next(item for item in projects.json()["items"] if item["current"])
        tree = client.get(
            "/api/projects/tree",
            params={"project_path": current["path"], "relative_path": "."},
        )

    assert projects.status_code == 200
    assert tree.status_code == 200
    assert tree.json()["project"]["name"] == current["name"]


def test_chat_persists_exact_project_context_for_mobile_and_desktop(tmp_path):
    with make_client(tmp_path) as client:
        current = next(
            item for item in client.get("/api/projects").json()["items"] if item["current"]
        )
        response = client.post(
            "/api/chat",
            json={
                "message": "检查当前项目",
                "thread_id": "project-thread",
                "project_context": {
                    "project_path": current["path"],
                    "relative_path": ".",
                    "selected_files": ["main.py"],
                },
            },
        )
        session = client.get("/api/sessions/project-thread")

    assert response.status_code == 200
    assert session.json()["state"]["project_context"]["project_path"] == current["path"]


def test_chat_can_use_previously_uploaded_attachment(tmp_path):
    with make_client(tmp_path) as client:
        uploaded = client.post(
            "/api/attachments",
            json={
                "filename": "remote.md",
                "content_type": "text/markdown",
                "data_base64": base64.b64encode("远程附件".encode()).decode(),
            },
        )
        response = client.post(
            "/api/chat",
            json={
                "message": "分析附件",
                "attachment_ids": [uploaded.json()["id"]],
                "thread_id": "remote-mobile",
            },
        )

    assert response.status_code == 200
    assert response.json()["output"]["status"] == "success"


def test_connector_can_stage_a_streamed_local_attachment(tmp_path):
    staged = tmp_path / "remote_downloads" / "blob-123.md"
    staged.parent.mkdir()
    staged.write_text("手机端流式附件", encoding="utf-8")
    with make_client(tmp_path) as client:
        response = client.post(
            "/api/attachments/local",
            json={
                "filename": "phone-note.md",
                "content_type": "text/markdown",
                "path": str(staged),
            },
        )

    assert response.status_code == 200
    stored = tmp_path / "data" / "uploads" / response.json()["id"] / "source.md"
    assert stored.read_text(encoding="utf-8") == "手机端流式附件"


def test_connector_local_attachment_rejects_paths_outside_staging(tmp_path):
    forbidden = tmp_path / "outside.md"
    forbidden.write_text("不能读取", encoding="utf-8")
    with make_client(tmp_path) as client:
        response = client.post(
            "/api/attachments/local",
            json={
                "filename": "outside.md",
                "content_type": "text/markdown",
                "path": str(forbidden),
            },
        )

    assert response.status_code == 403


def test_explicit_knowledge_note_is_durable_without_model_execution(tmp_path):
    with make_client(tmp_path) as client:
        response = client.post(
            "/api/knowledge-notes",
            json={
                "title": "客户偏好",
                "content": "客户更喜欢简洁的周报",
                "source": "android",
            },
        )
        history = client.get("/api/history")

    assert response.status_code == 201
    knowledge_file = tmp_path / "knowledge" / response.json()["name"]
    assert knowledge_file.is_file()
    assert "客户更喜欢简洁的周报" in knowledge_file.read_text(encoding="utf-8")
    assert history.json()["items"][-1]["task_type"] == "knowledge_archive"


def test_mobile_history_returns_the_authoritative_remote_thread(tmp_path):
    with make_client(tmp_path) as client:
        client.post(
            "/api/chat",
            json={
                "message": "以前的问题",
                "thread_id": "remote-mobile",
            },
        )
        response = client.post("/api/mobile-history", json={})

    assert response.status_code == 200
    payload = response.json()
    assert payload["type"] == "history"
    assert [item["role"] for item in payload["messages"]] == ["user", "assistant"]
    assert payload["messages"][0]["content"] == "以前的问题"


def test_mobile_projects_returns_authorized_catalog(tmp_path):
    with make_client(tmp_path) as client:
        response = client.post("/api/mobile-projects", json={})

    assert response.status_code == 200
    assert response.json()["type"] == "projects"
    assert any(item["current"] for item in response.json()["items"])


def test_ag_ui_stream_emits_lifecycle_routing_and_text_events(tmp_path):
    payload = {
        "threadId": "thread-1",
        "runId": "run-1",
        "state": {},
        "messages": [{"id": "user-1", "role": "user", "content": "写一个AI计划"}],
        "tools": [],
        "context": [],
        "forwardedProps": {},
    }
    with make_client(tmp_path) as client:
        response = client.post("/api/ag-ui", json=payload)
        session = client.get("/api/sessions/thread-1")
        run_status = client.get("/api/runs/run-1")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert '"type":"RUN_STARTED"' in response.text
    assert '"name":"bigbox.routing"' in response.text
    assert '"name":"bigbox.plan"' in response.text
    assert '"name":"bigbox.verification"' in response.text
    assert '"name":"bigbox.progress"' in response.text
    assert '"type":"TEXT_MESSAGE_CONTENT"' in response.text
    assert '"type":"RUN_FINISHED"' in response.text

    events = _sse_events(response.text)
    assert sum(event.get("type") == "TEXT_MESSAGE_CONTENT" for event in events) == 1
    routing = next(event["value"] for event in events if event.get("name") == "bigbox.routing")
    plan = next(event["value"] for event in events if event.get("name") == "bigbox.plan")
    finished = next(event for event in events if event.get("type") == "RUN_FINISHED")
    final_state = finished["result"]
    assert routing["task_type"] == final_state["routing"]["task_type"]
    assert routing["selected_agent"] == final_state["routing"]["selected_agent"]
    assert routing["reason"] == final_state["routing"]["reason"]
    assert plan == final_state["autonomy"]["plan"]

    assert session.status_code == 200
    assert run_status.json()["status"] == "complete"
    assert run_status.json()["checkpoint_thread_id"] == "thread-1:run-1"
    assert run_status.json()["last_node"] == "finalize"
    assert [item["role"] for item in session.json()["messages"]] == [
        "user",
        "assistant",
    ]


def test_ag_ui_holds_runtime_generation_lease_until_stream_finishes(
    monkeypatch,
    tmp_path,
):
    original_ainvoke = AgentGraph.ainvoke
    started = threading.Event()
    release = threading.Event()

    async def slow_ainvoke(self, *args, **kwargs):
        started.set()
        await asyncio.to_thread(release.wait, 5)
        return await original_ainvoke(self, *args, **kwargs)

    monkeypatch.setattr(AgentGraph, "ainvoke", slow_ainvoke)
    payload = {
        "threadId": "thread-generation",
        "runId": "run-generation",
        "state": {},
        "messages": [{"id": "user-generation", "role": "user", "content": "写计划"}],
        "tools": [],
        "context": [],
        "forwardedProps": {},
    }
    response_box = {}

    with make_client(tmp_path) as client:
        worker = threading.Thread(
            target=lambda: response_box.setdefault(
                "response",
                client.post("/api/ag-ui", json=payload),
            )
        )
        worker.start()
        try:
            assert started.wait(timeout=2)
            container = client.app.state.container
            registry = container.run_registry
            assert registry.runtime_for("run-generation") is container.runtime
            assert registry.generation_for("run-generation") == 1
            assert container.diagnostics()["active_leases"] == 1
        finally:
            release.set()
            worker.join(timeout=10)

        assert worker.is_alive() is False
        assert response_box["response"].status_code == 200
        assert container.diagnostics()["active_leases"] == 0


def test_delete_session_removes_messages_and_summary(tmp_path):
    with make_client(tmp_path) as client:
        created = client.post(
            "/api/chat",
            json={"message": "写一个计划", "thread_id": "delete-session"},
        )
        sessions = client.app.state.container.runtime.context_engine.sessions
        assert sessions.compare_and_swap_summary(
            "delete-session",
            0,
            {
                "text": "derived",
                "covers_message_ids": [],
                "updated_at": "now",
                "revision": 1,
            },
        )
        deleted = client.delete("/api/sessions/delete-session")
        restored = client.get("/api/sessions/delete-session")

    assert created.status_code == 200
    assert deleted.status_code == 204
    assert restored.json()["messages"] == []
    assert restored.json()["summary"] == {}


def test_ag_ui_forwards_each_final_response_chunk(monkeypatch, tmp_path):
    async def fake_stream(self, *, on_delta, **_kwargs):
        on_delta("第一段")
        await asyncio.sleep(0)
        on_delta("第二段")
        return AIMessage(content="第一段第二段"), "stream"

    monkeypatch.setattr(FinalResponseComposer, "stream", fake_stream)
    payload = {
        "threadId": "thread-stream",
        "runId": "run-stream",
        "state": {},
        "messages": [{"id": "user-stream", "role": "user", "content": "分析方案"}],
        "tools": [],
        "context": [],
        "forwardedProps": {},
    }
    with make_client(tmp_path) as client:
        response = client.post("/api/ag-ui", json=payload)

    events = _sse_events(response.text)
    deltas = [
        event["delta"]
        for event in events
        if event.get("type") == "TEXT_MESSAGE_CONTENT"
    ]
    assert deltas == ["第一段", "第二段"]
    assert sum(event.get("type") == "TEXT_MESSAGE_START" for event in events) == 1
    assert sum(event.get("type") == "TEXT_MESSAGE_END" for event in events) == 1


def test_interrupted_final_stream_emits_error_without_persisting_partial_answer(
    monkeypatch,
    tmp_path,
):
    async def interrupted_stream(self, *, on_delta, **_kwargs):
        on_delta("未完成片段")
        raise RuntimeError("stream interrupted")

    monkeypatch.setattr(FinalResponseComposer, "stream", interrupted_stream)
    payload = {
        "threadId": "thread-interrupted",
        "runId": "run-interrupted",
        "state": {},
        "messages": [
            {"id": "user-interrupted", "role": "user", "content": "分析方案"}
        ],
        "tools": [],
        "context": [],
        "forwardedProps": {},
    }
    with make_client(tmp_path) as client:
        response = client.post("/api/ag-ui", json=payload)
        session = client.get("/api/sessions/thread-interrupted")

    events = _sse_events(response.text)
    assert any(
        event.get("type") == "TEXT_MESSAGE_CONTENT"
        and event.get("delta") == "未完成片段"
        for event in events
    )
    assert any(event.get("type") == "RUN_ERROR" for event in events)
    assert not any(event.get("type") == "TEXT_MESSAGE_END" for event in events)
    assert session.status_code == 200
    assert not any(
        message["role"] == "assistant" for message in session.json()["messages"]
    )


def test_ag_ui_producer_failure_emits_run_error_and_reaps_run(
    monkeypatch,
    tmp_path,
):
    async def fail_workflow(self, *args, **kwargs):
        raise RuntimeError("producer failed")

    monkeypatch.setattr(AgentGraph, "ainvoke", fail_workflow)
    payload = {
        "threadId": "thread-failure",
        "runId": "run-failure",
        "state": {},
        "messages": [{"id": "user-failure", "role": "user", "content": "触发失败"}],
        "tools": [],
        "context": [],
        "forwardedProps": {},
    }

    with make_client(tmp_path) as client:
        response = client.post("/api/ag-ui", json=payload)
        with client.app.state.active_runs_lock:
            remaining = dict(client.app.state.active_runs)

    assert '"type":"RUN_ERROR"' in response.text
    assert '"code":"RuntimeError"' in response.text
    assert remaining == {}


def test_ag_ui_client_disconnect_cancels_and_reaps_workflow(
    monkeypatch,
    tmp_path,
):
    async def wait_forever(self, *args, **kwargs):
        await asyncio.Event().wait()

    monkeypatch.setattr(AgentGraph, "ainvoke", wait_forever)

    async def exercise():
        settings = Settings(
            _env_file=None,
            llm_provider="local",
            memory_backend="local",
            bigbox_memory_dir=tmp_path / "disconnect-data",
            run_cancel_timeout_seconds=0.5,
        )
        app = create_app(settings, env_path=tmp_path / ".env")
        endpoint = next(
            route.endpoint for route in app.routes if getattr(route, "path", None) == "/api/ag-ui"
        )
        payload = RunAgentInput.model_validate(
            {
                "threadId": "thread-disconnect",
                "runId": "run-disconnect",
                "state": {},
                "messages": [
                    {
                        "id": "user-disconnect",
                        "role": "user",
                        "content": "保持运行",
                    }
                ],
                "tools": [],
                "context": [],
                "forwardedProps": {},
            }
        )

        async def receive():
            return {"type": "http.disconnect"}

        scope = {
            "type": "http",
            "method": "POST",
            "path": "/api/ag-ui",
            "headers": [],
            "query_string": b"",
            "app": app,
        }
        request = Request(scope, receive)

        async with app.router.lifespan_context(app):
            response = endpoint(payload, request)
            chunks = [chunk async for chunk in response.body_iterator]
            active = dict(app.state.active_runs)
            leaked = [
                task
                for task in asyncio.all_tasks()
                if task.get_name() == "bigbox-run-run-disconnect" and not task.done()
            ]

        assert chunks == []
        assert active == {}
        assert leaked == []

    asyncio.run(exercise())


def test_ag_ui_maps_approval_events_to_named_custom_events(
    monkeypatch,
    tmp_path,
):
    original_ainvoke = AgentGraph.ainvoke

    async def invoke_with_approval_events(
        self,
        *args,
        progress_callback=None,
        run_id="",
        **kwargs,
    ):
        progress_callback(
            {
                "type": "approval_required",
                "run_id": run_id,
                "approval_id": "approval-stream-1",
                "tool_call_id": "tool-stream-1",
                "tool_name": "write_workspace_file",
            }
        )
        progress_callback(
            {
                "type": "approval_resolved",
                "run_id": run_id,
                "approval_id": "approval-stream-1",
                "tool_call_id": "tool-stream-1",
                "decision": "approved",
            }
        )
        return await original_ainvoke(
            self,
            *args,
            progress_callback=progress_callback,
            run_id=run_id,
            **kwargs,
        )

    monkeypatch.setattr(AgentGraph, "ainvoke", invoke_with_approval_events)
    payload = {
        "threadId": "thread-approval",
        "runId": "run-approval",
        "state": {},
        "messages": [{"id": "user-approval", "role": "user", "content": "写一个计划"}],
        "tools": [],
        "context": [],
        "forwardedProps": {},
    }

    with make_client(tmp_path) as client:
        response = client.post("/api/ag-ui", json=payload)

    assert '"name":"bigbox.approval_request"' in response.text
    assert '"name":"bigbox.approval_resolved"' in response.text
    assert '"tool_call_id":"tool-stream-1"' in response.text


def test_frontend_contains_process_local_approval_state_machine(tmp_path):
    with make_client(tmp_path) as client:
        script = client.get("/static/app.js")
        styles = client.get("/static/styles.css")

    for state in (
        "pending",
        "approving",
        "denying",
        "approved",
        "denied",
        "timeout",
        "cancelled",
    ):
        assert state in script.text
    assert "bigbox.approval_request" in script.text
    assert "应用重启后待审批任务不会继续" in script.text
    assert "/api/approvals" in script.text
    assert "requestAnimationFrame" in script.text
    assert "回复中断，可重试" in script.text
    assert ".approval-card" in styles.text


def test_frontend_exposes_runtime_generation_and_safe_config_errors(tmp_path):
    with make_client(tmp_path) as client:
        script = client.get("/static/app.js")
        page = client.get("/")

    assert 'id="model-runtime-status"' in page.text
    assert 'id="integration-runtime-status"' in page.text
    assert "runtimeTransitionText" in script.text
    assert "configurationErrorMessage" in script.text
    assert "Generation" in script.text
    assert "当前有任务正在运行" in script.text


def test_attachment_upload_can_be_used_by_ag_ui(tmp_path):
    with make_client(tmp_path) as client:
        uploaded = client.post(
            "/api/attachments",
            json={
                "filename": "brief.md",
                "content_type": "text/markdown",
                "data_base64": base64.b64encode("产品需求".encode()).decode(),
            },
        )
        payload = {
            "threadId": "thread-file",
            "runId": "run-file",
            "state": {"attachment_ids": [uploaded.json()["id"]]},
            "messages": [
                {
                    "id": "user-file",
                    "role": "user",
                    "content": "分析这个附件",
                }
            ],
            "tools": [],
            "context": [],
            "forwardedProps": {},
        }
        response = client.post("/api/ag-ui", json=payload)

    assert uploaded.status_code == 200
    assert uploaded.json()["kind"] == "document"
    assert response.status_code == 200
    assert '"type":"RUN_FINISHED"' in response.text


def test_model_config_is_masked_and_persisted(tmp_path):
    with make_client(tmp_path) as client:
        response = client.put(
            "/api/model-config",
            json={
                "provider": "qwen",
                "model": "qwen3.8-max-preview",
                "api_key": "test-secret-key",
                "reasoning_effort": "medium",
                "temperature": 0.6,
            },
        )
        config = client.get("/api/model-config")
        runtime_status = client.get("/api/status")

    assert response.status_code == 200
    assert response.json()["status"] == "applied"
    assert response.json()["generation"] == 2
    assert response.json()["active_provider"] == "qwen"
    assert config.json()["qwen_key_configured"] is True
    assert "test-secret-key" not in config.text
    assert runtime_status.json()["runtime"]["generation"] == 2
    assert runtime_status.json()["runtime"]["phase"] == "ready"
    env_text = (tmp_path / ".env").read_text(encoding="utf-8")
    assert "QWEN_API_KEY=test-secret-key" in env_text


def test_identical_model_config_skips_runtime_and_env_write(tmp_path):
    with make_client(tmp_path) as client:
        original_runtime = client.app.state.container.runtime
        response = client.put(
            "/api/model-config",
            json={
                "provider": "local",
                "model": "local-planner",
                "reasoning_effort": "medium",
                "temperature": 0.2,
            },
        )

    assert response.status_code == 200
    assert response.json() == {
        "status": "skipped",
        "reason": "unchanged",
        "generation": 1,
        "active_provider": "local",
        "key_updated": False,
    }
    assert client.app.state.container.runtime is original_runtime
    assert not (tmp_path / ".env").exists()


def test_model_config_busy_keeps_settings_and_env_unchanged(tmp_path):
    env_path = tmp_path / ".env"
    env_path.write_text("ORIGINAL=value\n", encoding="utf-8")

    with make_client(tmp_path) as client:
        container = client.app.state.container
        original_runtime = container.runtime
        lease = client.portal.call(container.acquire_runtime)
        try:
            response = client.put(
                "/api/model-config",
                json={
                    "provider": "openai",
                    "model": "gpt-5",
                    "api_key": "must-not-persist",
                    "reasoning_effort": "medium",
                    "temperature": 0.2,
                },
            )
        finally:
            client.portal.call(container.release_runtime, lease)

    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "runtime_busy"
    assert response.json()["detail"]["active_leases"] == 1
    assert container.runtime is original_runtime
    assert container.settings.llm_provider == "local"
    assert env_path.read_text(encoding="utf-8") == "ORIGINAL=value\n"
    assert "must-not-persist" not in response.text


def test_model_config_candidate_failure_keeps_old_runtime_and_env(
    monkeypatch,
    tmp_path,
):
    env_path = tmp_path / ".env"
    env_path.write_text("ORIGINAL=value\n", encoding="utf-8")

    with make_client(tmp_path) as client:
        container = client.app.state.container
        original_runtime = container.runtime
        original_builder = container._build_runtime

        def fail_build(candidate_settings):
            if candidate_settings.openai_model == "gpt-5":
                raise RuntimeError("candidate secret must not escape")
            return original_builder(candidate_settings)

        monkeypatch.setattr(container, "_build_runtime", fail_build)
        response = client.put(
            "/api/model-config",
            json={
                "provider": "openai",
                "model": "gpt-5",
                "api_key": "must-not-persist",
                "reasoning_effort": "medium",
                "temperature": 0.2,
            },
        )

    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "runtime_apply_failed"
    assert response.json()["detail"]["stage"] == "build"
    assert "candidate secret" not in response.text
    assert container.runtime is not original_runtime
    assert container.generation == 1
    assert container.settings.llm_provider == "local"
    assert env_path.read_text(encoding="utf-8") == "ORIGINAL=value\n"


def test_environment_config_rejects_newline_injection(tmp_path):
    with make_client(tmp_path) as client:
        model_response = client.put(
            "/api/model-config",
            json={
                "provider": "qwen",
                "model": "safe-model\nOPENAI_API_KEY=injected",
                "reasoning_effort": "medium",
                "temperature": 0.6,
            },
        )
        integration_response = client.put(
            "/api/integration-config",
            json={
                "cursor_base_url": "https://api.cursor.com",
                "factory_api_key": "safe\nN8N_API_KEY=injected",
            },
        )

    assert model_response.status_code == 422
    assert integration_response.status_code == 422
    assert not (tmp_path / ".env").exists()


def test_qwen_temperature_is_validated(tmp_path):
    with make_client(tmp_path) as client:
        response = client.put(
            "/api/model-config",
            json={
                "provider": "qwen",
                "model": "qwen3.8-max-preview",
                "reasoning_effort": "xhigh",
                "temperature": 0.2,
            },
        )

    assert response.status_code == 422


def test_cloud_provider_rejects_local_model_id(tmp_path):
    with make_client(tmp_path) as client:
        response = client.put(
            "/api/model-config",
            json={
                "provider": "qwen",
                "model": "local-planner",
                "reasoning_effort": "xhigh",
                "temperature": 0.6,
            },
        )

    assert response.status_code == 422


def test_integration_config_masks_keys_and_hot_reloads(tmp_path):
    with make_client(tmp_path) as client:
        response = client.put(
            "/api/integration-config",
            json={
                "enable_codex_tool": True,
                "enable_factory_tool": True,
                "factory_api_key": "factory-test-secret",
                "factory_model": "factory-model",
                "factory_autonomy": "low",
                "enable_kimi_tool": True,
                "kimi_model": "",
                "enable_cursor_cloud_tool": True,
                "cursor_api_key": "cursor-test-secret",
                "cursor_base_url": "https://api.cursor.com",
                "cursor_model": "composer-2",
                "n8n_webhook_url": "https://example.com/webhook",
                "n8n_api_key": "n8n-test-secret",
            },
        )
        config = client.get("/api/integration-config")

    assert response.status_code == 200
    assert response.json()["status"] == "applied"
    assert response.json()["generation"] == 2
    assert config.json()["cursor_key_configured"] is True
    assert config.json()["factory_key_configured"] is True
    assert "test-secret" not in config.text
    env_text = (tmp_path / ".env").read_text(encoding="utf-8")
    assert "CURSOR_API_KEY=cursor-test-secret" in env_text
    assert "FACTORY_API_KEY=factory-test-secret" in env_text
    assert "N8N_API_KEY=n8n-test-secret" in env_text


def test_integration_commit_failure_rolls_back_runtime_and_env(
    monkeypatch,
    tmp_path,
):
    env_path = tmp_path / ".env"
    env_path.write_text("ORIGINAL=value\n", encoding="utf-8")

    def fail_commit(_transaction):
        raise OSError("disk secret must not escape")

    monkeypatch.setattr("web.configuration.EnvFileTransaction.commit", fail_commit)
    with make_client(tmp_path) as client:
        container = client.app.state.container
        original_runtime = container.runtime
        response = client.put(
            "/api/integration-config",
            json={
                "enable_codex_tool": False,
                "cursor_base_url": "https://api.cursor.com",
            },
        )

    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "runtime_apply_failed"
    assert response.json()["detail"]["stage"] == "commit"
    assert "disk secret" not in response.text
    assert container.runtime is not original_runtime
    assert container.generation == 1
    assert container.settings.enable_codex_tool is True
    assert env_path.read_text(encoding="utf-8") == "ORIGINAL=value\n"


def test_integration_config_rejects_insecure_cursor_url(tmp_path):
    with make_client(tmp_path) as client:
        response = client.put(
            "/api/integration-config",
            json={
                "cursor_base_url": "http://api.cursor.com",
            },
        )

    assert response.status_code == 422


def test_capability_api_manages_skills_and_mcp(tmp_path):
    server = Path(__file__).parent / "fixtures" / "mcp_stdio_server.py"
    with make_client(tmp_path) as client:
        original_runtime = client.app.state.container.runtime
        snapshot = client.get("/api/capabilities")
        skill_id = snapshot.json()["skills"][0]["id"]
        toggled = client.put(
            f"/api/capabilities/skills/{skill_id}",
            json={"enabled": False},
        )
        runtime_after_skill_toggle = client.app.state.container._runtime
        created = client.post(
            "/api/capabilities/mcp",
            json={
                "name": "Python MCP",
                "transport": "stdio",
                "command": sys.executable,
                "args": [str(server)],
                "environment": {"TOKEN": "secret"},
                "enabled": True,
            },
        )
        server_id = created.json()["id"]
        tested = client.post(f"/api/capabilities/mcp/{server_id}/test")
        deleted = client.delete(f"/api/capabilities/mcp/{server_id}")

    assert snapshot.status_code == 200
    assert toggled.json()["enabled"] is False
    assert original_runtime is not None
    assert runtime_after_skill_toggle is not None
    assert runtime_after_skill_toggle is not original_runtime
    assert created.status_code == 201
    assert created.json()["environment_keys"] == ["TOKEN"]
    assert "secret" not in created.text
    assert tested.json()["ok"] is True
    assert deleted.status_code == 204


def test_capability_rebuild_is_deferred_while_runtime_lease_is_active(tmp_path):
    with make_client(tmp_path) as client:
        container = client.app.state.container
        original_runtime = container.runtime
        skill_id = client.get("/api/capabilities").json()["skills"][0]["id"]
        lease = client.portal.call(container.acquire_runtime)
        response = client.put(
            f"/api/capabilities/skills/{skill_id}",
            json={"enabled": False},
        )

        assert response.status_code == 200
        transition = response.json()["runtime_transition"]
        assert transition["status"] == "deferred"
        assert transition["reason"] == "skill_toggled"
        assert transition["active_leases"] == 1
        assert container.runtime is original_runtime
        assert container.diagnostics()["pending_rebuild"] is True

        client.portal.call(container.release_runtime, lease)

        assert container.runtime is not original_runtime
        assert container.generation == 2
        assert container.diagnostics()["pending_rebuild"] is False


def test_permission_api_persists_authorized_directory(tmp_path):
    allowed = tmp_path / "outside"
    allowed.mkdir()
    with make_client(tmp_path) as client:
        response = client.put(
            "/api/capabilities/permissions",
            json={
                "roots": [str(allowed)],
                "command_mode": "full",
                "manager_access": True,
            },
        )
        snapshot = client.get("/api/capabilities")

    assert response.status_code == 200
    assert response.json()["command_mode"] == "full"
    assert response.json()["roots_source"] == "configured"
    assert snapshot.json()["permissions"]["roots"] == [str(allowed.resolve())]


def test_permission_ui_explains_safe_default_and_explicit_reset(tmp_path):
    with make_client(tmp_path) as client:
        snapshot = client.get("/api/capabilities")
        script = client.get("/static/app.js")
        page = client.get("/")

    assert snapshot.json()["permissions"]["roots_source"] == "default"
    assert snapshot.json()["permissions"]["roots"] == [snapshot.json()["runtime_workspace"]]
    assert "当前仅授权项目工作区" in script.text
    assert "恢复安全默认值" in page.text
    assert "permission-reset-safe" in script.text

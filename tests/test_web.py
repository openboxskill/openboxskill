import base64

from fastapi.testclient import TestClient

from capabilities.manager import CapabilityManager
from config.settings import Settings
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


def test_project_tree_api_exposes_authorized_runtime_project(tmp_path):
    with make_client(tmp_path) as client:
        projects = client.get("/api/projects")
        current = next(
            item for item in projects.json()["items"] if item["current"]
        )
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
            item
            for item in client.get("/api/projects").json()["items"]
            if item["current"]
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

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert '"type":"RUN_STARTED"' in response.text
    assert '"name":"bigbox.routing"' in response.text
    assert '"name":"bigbox.plan"' in response.text
    assert '"name":"bigbox.verification"' in response.text
    assert '"name":"bigbox.progress"' in response.text
    assert '"type":"TEXT_MESSAGE_CONTENT"' in response.text
    assert '"type":"RUN_FINISHED"' in response.text

    assert session.status_code == 200
    assert [item["role"] for item in session.json()["messages"]] == [
        "user",
        "assistant",
    ]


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

    assert response.status_code == 200
    assert response.json()["active_provider"] == "qwen"
    assert config.json()["qwen_key_configured"] is True
    assert "test-secret-key" not in config.text
    env_text = (tmp_path / ".env").read_text(encoding="utf-8")
    assert "QWEN_API_KEY=test-secret-key" in env_text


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
    assert config.json()["cursor_key_configured"] is True
    assert config.json()["factory_key_configured"] is True
    assert "test-secret" not in config.text
    env_text = (tmp_path / ".env").read_text(encoding="utf-8")
    assert "CURSOR_API_KEY=cursor-test-secret" in env_text
    assert "FACTORY_API_KEY=factory-test-secret" in env_text
    assert "N8N_API_KEY=n8n-test-secret" in env_text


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
    with make_client(tmp_path) as client:
        snapshot = client.get("/api/capabilities")
        skill_id = snapshot.json()["skills"][0]["id"]
        toggled = client.put(
            f"/api/capabilities/skills/{skill_id}",
            json={"enabled": False},
        )
        created = client.post(
            "/api/capabilities/mcp",
            json={
                "name": "Python MCP",
                "transport": "stdio",
                "command": "python",
                "args": ["server.py"],
                "environment": {"TOKEN": "secret"},
                "enabled": True,
            },
        )
        server_id = created.json()["id"]
        tested = client.post(f"/api/capabilities/mcp/{server_id}/test")
        deleted = client.delete(f"/api/capabilities/mcp/{server_id}")

    assert snapshot.status_code == 200
    assert toggled.json()["enabled"] is False
    assert created.status_code == 201
    assert created.json()["environment_keys"] == ["TOKEN"]
    assert "secret" not in created.text
    assert tested.json()["ok"] is True
    assert deleted.status_code == 204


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
    assert snapshot.json()["permissions"]["roots"] == [str(allowed.resolve())]

import threading
import time
import urllib.error
from io import BytesIO
from pathlib import Path
from typing import Any

from mobile.connector.bigbox_adapter import BigboxAdapter, LocalApiError
from mobile.connector.client import Connector
from mobile.connector.service import start_remote_connector
from mobile.protocol.envelope import (
    EncryptedEnvelope,
    decrypt_payload,
    encrypt_file,
    encrypt_payload,
    generate_key,
)


class FakeRelay:
    def __init__(self, incoming: dict[str, Any] | None) -> None:
        self.incoming = incoming
        self.published: list[dict[str, Any]] = []
        self.acknowledged: list[str] = []
        self.heartbeats = 0
        self.blob_source = None
        self.deleted_blobs: list[str] = []

    def heartbeat(self) -> None:
        self.heartbeats += 1

    def next_message(self) -> dict[str, Any] | None:
        return self.incoming

    def publish(self, envelope: dict[str, Any]) -> None:
        self.published.append(envelope)

    def acknowledge(self, message_id: str) -> None:
        self.acknowledged.append(message_id)

    def download_blob(self, _blob_id: str, destination) -> None:
        destination.write_bytes(self.blob_source.read_bytes())

    def delete_blob(self, blob_id: str) -> None:
        self.deleted_blobs.append(blob_id)


def test_bigbox_adapter_sends_local_api_bearer_token(monkeypatch):
    captured = {}

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self):
            return b'{"status":"ok"}'

    def open_request(request, timeout):
        captured["request"] = request
        captured["timeout"] = timeout
        return Response()

    monkeypatch.setattr(
        "mobile.connector.bigbox_adapter.urllib.request.urlopen",
        open_request,
    )
    adapter = BigboxAdapter(api_token="local-web-token")

    assert adapter._default_post_json(
        "http://127.0.0.1:8000/api/mobile-history",
        {},
    ) == {"status": "ok"}
    assert captured["request"].get_header("Authorization") == (
        "Bearer local-web-token"
    )


def test_bigbox_adapter_decodes_only_structured_local_api_errors(monkeypatch):
    body = BytesIO(
        b'{"detail":{"code":"project_binding_required",'
        b'"message":"Select and confirm a local checkout before moving the task",'
        b'"private_path":"C:\\\\private"}}'
    )

    def reject(request, timeout):
        raise urllib.error.HTTPError(
            request.full_url,
            422,
            "Unprocessable Entity",
            {},
            body,
        )

    monkeypatch.setattr(
        "mobile.connector.bigbox_adapter.urllib.request.urlopen",
        reject,
    )

    try:
        BigboxAdapter()._default_post_json("http://127.0.0.1/api/demo", {})
    except LocalApiError as exc:
        assert exc.status == 422
        assert exc.code == "project_binding_required"
        assert exc.message == (
            "Select and confirm a local checkout before moving the task"
        )
        assert "private" not in str(exc.__dict__)
    else:
        raise AssertionError("Expected a structured local API error")


def test_bigbox_adapter_extracts_the_public_result():
    calls = []

    def post(url, payload):
        calls.append((url, payload))
        return {
            "selected_agent": "work_agent",
            "task_type": "work",
            "final_result": {"result": "处理完成"},
        }

    adapter = BigboxAdapter("http://127.0.0.1:9876", post_json=post)

    assert adapter.invoke({"type": "text", "text": "执行任务"}) == {
        "type": "text",
        "text": "处理完成",
        "agent": "work_agent",
        "task_type": "work",
    }
    assert calls == [
        (
            "http://127.0.0.1:9876/api/chat",
            {
                "message": "执行任务",
                "attachment_ids": [],
                "thread_id": "remote-mobile",
            },
        )
    ]


def test_bigbox_adapter_returns_mobile_projects_and_forwards_selection():
    calls = []

    def post(url, payload):
        calls.append((url, payload))
        if url.endswith("/api/mobile-projects"):
            return {
                "items": [
                    {
                        "name": "demo",
                        "path": "C:\\Projects\\demo",
                        "kind": "Python",
                    }
                ]
            }
        return {
            "selected_agent": "work_agent",
            "task_type": "work",
            "final_result": {"result": "ok"},
        }

    adapter = BigboxAdapter(post_json=post)
    projects = adapter.invoke({"type": "project_request"})
    context = {
        "project_name": "demo",
        "project_path": "C:\\Projects\\demo",
        "relative_path": ".",
        "selected_files": [],
    }
    adapter.invoke({"type": "text", "text": "检查项目", "project_context": context})

    assert projects["items"][0]["name"] == "demo"
    assert calls[-1][1]["project_context"] == context


def test_bigbox_adapter_prefers_opaque_project_id_and_hides_local_paths():
    calls = []
    project_id = "project_" + "a" * 32
    portable_key = "git_" + "b" * 64

    def post(url, payload):
        calls.append((url, payload))
        if url.endswith("/api/mobile-projects"):
            return {
                "items": [{"name": "demo", "path": r"C:\private\demo",
                           "project_id": project_id, "portable_key": portable_key}]
            }
        return {
            "project": {"name": "demo", "path": r"C:\private\demo",
                        "project_id": project_id, "portable_key": portable_key},
            "relative_path": ".",
            "entries": [],
        }

    adapter = BigboxAdapter(post_json=post)
    projects = adapter.invoke({"type": "project_request"})
    tree = adapter.invoke(
        {"type": "project_tree_request", "project_id": project_id,
         "portable_key": portable_key}
    )

    assert "path" not in projects["items"][0]
    assert "path" not in tree["project"]
    assert calls[-1][1] == {
        "project_id": project_id,
        "portable_key": portable_key,
        "relative_path": ".",
    }


def test_bigbox_adapter_syncs_guidance_through_existing_reviewed_endpoints():
    get_calls = []
    post_calls = []
    delete_calls = []
    project_id = "project_" + "c" * 32

    def get(url):
        get_calls.append(url)
        return {
            "profile_project_path": r"C:\private\demo",
            "rules": [{
                "path": r"C:\private\demo\AGENTS.md",
                "scope": "project",
                "editable_relative_path": ".",
                "content": "rule",
            }],
        }

    def post(url, payload):
        post_calls.append((url, payload))
        return {
            "path": r"C:\private\demo\AGENTS.md",
            "after_sha256": "d" * 64,
            "preview_token": "guidance_preview_" + "e" * 32,
        }

    def delete(url, payload):
        delete_calls.append((url, payload))
        return {"deleted": True, "event": {"target_path": r"C:\private\demo\AGENTS.md"}}

    adapter = BigboxAdapter(post_json=post, get_json=get, delete_json=delete)
    profile = adapter.invoke(
        {"type": "project_profile_request", "project_id": project_id}
    )
    preview = adapter.invoke(
        {"type": "guidance_preview", "project_id": project_id,
         "filename": "AGENTS.md", "content": "new rule", "thread_id": "phone"}
    )
    removed = adapter.invoke(
        {"type": "guidance_history_delete", "project_id": project_id,
         "filename": "AGENTS.md", "version_id": "guidance_version_123",
         "confirmed": True}
    )

    assert "profile_project_path" not in profile
    assert profile["rules"][0]["display_path"] == "AGENTS.md"
    assert "C:\\private" not in str(profile)
    assert "path" not in preview
    assert post_calls[0][0].endswith("/api/projects/guidance/preview")
    assert post_calls[0][1]["project_id"] == project_id
    assert delete_calls[0][0].endswith(
        "/api/projects/guidance/history/guidance_version_123"
    )
    assert "target_path" not in removed["event"]
    assert f"project_id={project_id}" in get_calls[0]


def test_bigbox_adapter_exposes_explicit_cross_host_binding_protocol():
    calls = []
    portable_key = "git_" + "1" * 64
    source_host = "host_" + "2" * 32
    source_project = "project_" + "3" * 32
    local_project = "project_" + "4" * 32

    def get(url):
        calls.append(("GET", url, None))
        return {"items": [{"project_id": local_project}], "count": 1}

    def post(url, payload):
        calls.append(("POST", url, payload))
        return {"binding": {"local_project_id": local_project}}

    def delete(url, payload):
        calls.append(("DELETE", url, payload))
        return {"deleted": True, "event": {"action": "delete_project_binding"}}

    adapter = BigboxAdapter(get_json=get, post_json=post, delete_json=delete)
    candidates = adapter.invoke(
        {"type": "project_binding_candidates", "portable_key": portable_key}
    )
    binding = adapter.invoke(
        {"type": "project_binding_confirm", "source_host_id": source_host,
         "source_project_id": source_project, "portable_key": portable_key,
         "local_project_id": local_project, "confirmed": True}
    )
    listed = adapter.invoke({"type": "project_bindings_request"})
    removed = adapter.invoke(
        {"type": "project_binding_delete", "source_host_id": source_host,
         "source_project_id": source_project, "confirmed": True}
    )

    assert candidates["count"] == 1
    assert binding["binding"]["local_project_id"] == local_project
    assert calls[0][0] == "GET"
    assert f"portable_key={portable_key}" in calls[0][1]
    assert calls[1][2]["confirmed"] is True
    assert listed["count"] == 1
    assert removed["event"]["action"] == "delete_project_binding"
    assert calls[-1][0] == "DELETE"


def test_bigbox_adapter_manages_authoritative_tasks_without_leaking_runtime_state():
    calls = []
    project_context = {
        "project_name": "demo",
        "project_path": r"C:\private\demo",
        "project_id": "project_" + "5" * 32,
        "project_host_id": "host_" + "6" * 32,
        "relative_path": ".",
    }
    session = {
        "thread_id": "task-one",
        "messages": [{"id": "m1", "role": "user", "content": "hello"}],
        "metadata": {"title": "Task", "pinned": False, "collaboration_mode": "build",
                     "task_permissions": {"roots": [r"C:\private\demo"]}},
        "state": {"project_context": project_context,
                  "execution_trace": [{"secret_path": r"C:\private\secret"}]},
        "updated_at": "2026-08-12T00:00:00Z",
    }

    def get(url):
        calls.append(("GET", url, None))
        if "/api/history?" in url:
            return {"items": [{"thread_id": "task-one", "project_context": project_context,
                               "result": {"path": r"C:\private\tool-output"}}],
                    "offset": 0, "total": 1, "has_more": False}
        return session

    def mutate(method):
        def operation(url, payload):
            calls.append((method, url, payload))
            return session
        return operation

    adapter = BigboxAdapter(
        get_json=get,
        post_json=mutate("POST"),
        patch_json=mutate("PATCH"),
        put_json=mutate("PUT"),
        delete_json=lambda url, payload: calls.append(("DELETE", url, payload)) or {},
    )
    listed = adapter.invoke({"type": "task_list_request", "search": "Task"})
    detail = adapter.invoke({"type": "task_detail_request", "thread_id": "task-one"})
    updated = adapter.invoke(
        {"type": "task_update", "thread_id": "task-one", "title": "Renamed",
         "pinned": True}
    )
    mode = adapter.invoke(
        {"type": "task_mode", "thread_id": "task-one", "mode": "plan"}
    )
    forked = adapter.invoke(
        {"type": "task_fork", "thread_id": "task-one", "new_thread_id": "task-two"}
    )
    deleted = adapter.invoke({"type": "task_delete", "thread_id": "task-one"})

    assert listed["items"][0]["project_context"] == {
        key: value for key, value in project_context.items() if key != "project_path"
    }
    assert detail["task"]["project_context"]["project_id"] == project_context["project_id"]
    assert "state" not in detail["task"]
    assert "task_permissions" not in detail["task"]["metadata"]
    assert r"C:\private" not in str(listed) + str(detail)
    assert updated["type"] == "task_update"
    assert mode["type"] == "task_mode"
    assert forked["type"] == "task_fork"
    assert deleted == {"type": "task_delete", "thread_id": "task-one", "deleted": True}
    assert any(call[0] == "PATCH" for call in calls)
    assert any(call[0] == "PUT" for call in calls)
    assert any(call[0] == "POST" and call[1].endswith("/fork") for call in calls)
    assert any(call[0] == "DELETE" for call in calls)
    assert "query=Task" in calls[0][1]
    assert "offset=0" in calls[0][1]


def test_bigbox_adapter_previews_and_executes_reviewed_task_project_move():
    calls = []
    target_project_id = "project_" + "7" * 32
    target_host_id = "host_" + "8" * 32
    portable_key = "git_" + "9" * 64
    revision = "2026-08-12T00:00:00Z"
    move_id = "project_move_" + "a" * 32

    def post(url, payload):
        calls.append((url, payload))
        if url.endswith("/preview"):
            return {
                "type": "session_project_move_preview",
                "thread_id": "task-one",
                "expected_updated_at": revision,
                "target_project_id": target_project_id,
                "target_project_path": r"C:\\private\\target",
                "goal": {
                    "goal_id": "goal-one",
                    "objective": "Finish move",
                    "status": "active",
                    "can_semantic_restart": True,
                    "continuation_run_id": "private-run",
                    "evidence": [{"path": r"C:\\private"}],
                },
                "automations": [{
                    "automation_id": "automation-one",
                    "name": "Daily",
                    "status": "active",
                    "can_retarget": True,
                    "prompt": "private prompt",
                    "pending_execution_id": "private-run",
                }],
                "worktrees": [{
                    "worktree_id": "worktree-one",
                    "branch": "codex/demo",
                    "status": "active",
                    "dirty": False,
                    "can_remove_preserving_branch": True,
                    "path": r"C:\\private\\worktree",
                    "repo_root": r"C:\\private",
                }],
                "required_options": {
                    "semantic_restart_goal": True,
                    "retarget_automations": True,
                    "remove_clean_worktrees": True,
                },
                "has_unsafe_blockers": False,
            }
        return {
            "type": "session_project_move",
            "changed": True,
            "task": {
                "thread_id": "task-one",
                "messages": [],
                "metadata": {
                    "collaboration_mode": "plan",
                    "task_permissions": {"roots": [r"C:\\private"]},
                },
                "state": {
                    "project_context": {
                        "project_id": target_project_id,
                        "project_host_id": "host_" + "b" * 32,
                        "project_path": r"C:\\private\\target",
                    },
                    "execution_trace": [{"path": r"C:\\private"}],
                },
                "updated_at": "2026-08-12T00:00:01Z",
            },
            "linked": {
                "goal_semantic_restart": True,
                "prepared_automation_ids": ["automation-one"],
                "finalized_automations": ["automation-one"],
                "removed_worktree_ids": ["worktree-one"],
            },
        }

    adapter = BigboxAdapter(post_json=post)
    target = {
        "target_project_id": target_project_id,
        "target_project_host_id": target_host_id,
        "target_portable_key": portable_key,
        "project_path": r"C:\\must-not-forward",
    }
    preview = adapter.invoke({
        "type": "task_project_move_preview",
        "thread_id": "task-one",
        "expected_updated_at": revision,
        **target,
    })
    executed = adapter.invoke({
        "type": "task_project_move_execute",
        "thread_id": "task-one",
        "expected_updated_at": revision,
        "move_id": move_id,
        "semantic_restart_goal": True,
        "retarget_automations": True,
        "remove_clean_worktrees": True,
        "confirmed": True,
        **target,
    })

    assert preview["type"] == "task_project_move_preview"
    assert preview["goal"]["objective"] == "Finish move"
    assert preview["automations"][0]["name"] == "Daily"
    assert preview["worktrees"][0]["branch"] == "codex/demo"
    assert executed["type"] == "task_project_move"
    assert executed["linked"] == {
        "goal_semantic_restart": True,
        "automations_retargeted": 1,
        "worktrees_removed": 1,
    }
    public = str(preview) + str(executed)
    for secret in (
        r"C:\\private", "private-run", "private prompt", "task_permissions",
        "execution_trace", "pending_execution_id", "repo_root",
    ):
        assert secret not in public
    assert calls[0] == (
        "http://127.0.0.1:8000/api/sessions/task-one/project-move/preview",
        {
            "expected_updated_at": revision,
            "target_project_id": target_project_id,
            "target_project_host_id": target_host_id,
            "target_portable_key": portable_key,
            "unbind": False,
        },
    )
    assert calls[1][1]["move_id"] == move_id
    assert calls[1][1]["confirmed"] is True
    assert "project_path" not in calls[0][1]


def test_bigbox_adapter_continues_the_selected_authoritative_task():
    calls = []

    def post(url, payload):
        calls.append((url, payload))
        return {
            "routing": {"selected_agent": "manager_agent", "task_type": "conversation"},
            "output": {"result": "continued"},
        }

    result = BigboxAdapter(post_json=post).invoke(
        {"type": "task_continue", "thread_id": "existing-task", "text": "继续"}
    )

    assert result["text"] == "continued"
    assert calls[0][1]["thread_id"] == "existing-task"


def test_bigbox_adapter_exports_and_imports_session_handoffs():
    calls = []
    bundle = {"schema_version": 1, "transfer_id": "handoff_demo"}

    def get(url):
        calls.append(("GET", url, None))
        return {"type": "session_handoff", "bundle": bundle}

    def post(url, payload):
        calls.append(("POST", url, payload))
        return {
            "created": True,
            "task": {
                "thread_id": "handoff_demo",
                "messages": [],
                "metadata": {"collaboration_mode": "plan"},
                "state": {"execution_trace": [{"path": r"C:\\private"}]},
            },
        }

    adapter = BigboxAdapter(get_json=get, post_json=post)
    exported = adapter.invoke({"type": "task_handoff_export", "thread_id": "task-one"})
    imported = adapter.invoke(
        {"type": "task_handoff_import", "bundle": bundle, "confirmed": True}
    )

    assert exported == {"type": "task_handoff", "bundle": bundle}
    assert imported["created"] is True
    assert imported["task"]["thread_id"] == "handoff_demo"
    assert "state" not in imported["task"]
    assert calls[0][1].endswith("/api/sessions/task-one/handoff")
    assert calls[1][1].endswith("/api/session-handoffs/import")
    assert calls[1][2]["confirmed"] is True


def test_bigbox_adapter_manages_goals_and_semantic_handoffs_without_runtime_state():
    calls = []
    bundle = {"schema_version": 1, "transfer_id": "goal_handoff_demo"}
    raw_goal = {
        "goal_id": "goal-one",
        "thread_id": "task-one",
        "objective": "完成目标",
        "success_criteria": ["测试通过"],
        "constraints": [],
        "status": "paused",
        "revision": 2,
        "auto_continue": True,
        "continuation_status": "paused",
        "continuation_run_id": "private-run",
        "lease_until": "private-lease",
        "evidence": [{"path": r"C:\\private"}],
    }

    def get(url):
        calls.append(("GET", url, None))
        if url.endswith("/events"):
            return {
                "events": [
                    {
                        "event_id": "event-one",
                        "goal_id": "goal-one",
                        "thread_id": "task-one",
                        "event_type": "run_recorded",
                        "actor": "runtime",
                        "from_status": "active",
                        "to_status": "active",
                        "created_at": "2026-08-12T00:00:00Z",
                        "payload": {"run_id": "private-run", "path": r"C:\\private"},
                    }
                ]
            }
        return raw_goal

    def post(url, payload):
        calls.append(("POST", url, payload))
        if url.endswith("/goal/handoff"):
            return {"bundle": bundle, "source_goal": raw_goal}
        if url.endswith("/goal-handoffs/import"):
            return {
                "session_created": True,
                "goal_created": True,
                "task": {"thread_id": "task-one", "messages": [], "metadata": {}},
                "goal": raw_goal,
            }
        return raw_goal

    def patch(url, payload):
        calls.append(("PATCH", url, payload))
        return raw_goal

    def delete(url, payload):
        calls.append(("DELETE", url, payload))
        return {"thread_id": "task-one", "status": "discarded"}

    adapter = BigboxAdapter(
        get_json=get,
        post_json=post,
        patch_json=patch,
        delete_json=delete,
    )
    detail = adapter.invoke({"type": "goal_detail_request", "thread_id": "task-one"})
    created = adapter.invoke(
        {"type": "goal_create", "thread_id": "task-one", "objective": "完成目标"}
    )
    updated = adapter.invoke(
        {"type": "goal_update", "thread_id": "task-one", "action": "resume"}
    )
    exported = adapter.invoke(
        {"type": "goal_handoff_export", "thread_id": "task-one", "confirmed": True}
    )
    imported = adapter.invoke(
        {"type": "goal_handoff_import", "bundle": bundle, "confirmed": True}
    )
    discarded = adapter.invoke(
        {"type": "goal_handoff_discard", "thread_id": "task-one"}
    )

    public = str(detail) + str(created) + str(updated) + str(exported) + str(imported)
    assert detail["goal"]["objective"] == "完成目标"
    assert detail["events"][0]["event_type"] == "run_recorded"
    assert "continuation_run_id" not in public
    assert "lease_until" not in public
    assert "private-run" not in public
    assert r"C:\\private" not in public
    assert exported["bundle"] == bundle
    assert imported["goal_created"] is True
    assert discarded["status"] == "discarded"
    assert any(call[0] == "POST" and call[1].endswith("/goal/handoff") for call in calls)
    assert any(call[0] == "POST" and call[1].endswith("/goal-handoffs/import") for call in calls)
    assert any(call[0] == "PATCH" and call[2] == {"action": "resume"} for call in calls)
    assert any(
        call[0] == "DELETE" and call[1].endswith("/goal-handoff?confirm=true")
        for call in calls
    )


def test_bigbox_adapter_accepts_the_serialized_web_api_shape():
    adapter = BigboxAdapter(
        post_json=lambda _url, _payload: {
            "routing": {
                "selected_agent": "manager_agent",
                "task_type": "conversation",
            },
            "output": {"result": "远程连接成功"},
        }
    )

    assert adapter.invoke({"type": "text", "text": "测试"}) == {
        "type": "text",
        "text": "远程连接成功",
        "agent": "manager_agent",
        "task_type": "conversation",
    }


def test_bigbox_adapter_never_sends_an_empty_mobile_reply():
    adapter = BigboxAdapter(
        post_json=lambda _url, _payload: {
            "routing": {
                "selected_agent": "work_agent",
                "task_type": "coding",
            },
            "output": {"result": "   "},
        }
    )

    result = adapter.invoke({"type": "text", "text": "再看看 cursor"})

    assert result["text"] == (
        "任务已经执行，但 Agent 没有返回文字结果。"
        "请重试一次，或补充更具体的要求。"
    )


def test_bigbox_adapter_returns_history_without_running_an_agent():
    calls = []

    def post(url, payload):
        calls.append((url, payload))
        return {
            "messages": [
                {"id": "one", "role": "user", "content": "以前的问题"},
                {"id": "two", "role": "assistant", "content": "以前的回答"},
            ],
            "updated_at": "2026-07-26T12:00:00Z",
        }

    result = BigboxAdapter(post_json=post).invoke({"type": "history_request"})

    assert result["type"] == "history"
    assert len(result["messages"]) == 2
    assert calls == [("http://127.0.0.1:8000/api/mobile-history", {})]


def test_bigbox_adapter_stages_remote_attachment_before_chat():
    calls = []

    def post(url, payload):
        calls.append((url, payload))
        if url.endswith("/api/attachments"):
            return {"id": "a" * 32}
        return {
            "routing": {"selected_agent": "knowledge_agent", "task_type": "knowledge"},
            "output": {"result": "附件已分析"},
        }

    result = BigboxAdapter(post_json=post).invoke(
        {
            "type": "attachment",
            "text": "分析文件",
            "filename": "brief.md",
            "content_type": "text/markdown",
            "data_base64": "ZGVtbw==",
        }
    )

    assert result["text"] == "附件已分析"
    assert calls[0][0].endswith("/api/attachments")
    assert calls[1][1]["attachment_ids"] == ["a" * 32]


def test_bigbox_adapter_archives_knowledge_without_an_llm_chat():
    calls = []

    def post(url, payload):
        calls.append((url, payload))
        return {"status": "saved", "name": "note.md"}

    result = BigboxAdapter(post_json=post).invoke(
        {"type": "knowledge_note", "text": "客户更喜欢简洁的周报"}
    )

    assert result["task_type"] == "knowledge_archive"
    assert calls == [
        (
            "http://127.0.0.1:8000/api/knowledge-notes",
            {
                "content": "客户更喜欢简洁的周报",
                "title": "手机记录",
                "source": "android",
            },
        )
    ]


def test_connector_decrypts_invokes_encrypts_and_only_then_acknowledges():
    key = generate_key()
    incoming = encrypt_payload(
        key,
        {"type": "text", "text": "你好"},
        sender="phone",
        recipient="computer",
    )
    relay = FakeRelay({"envelope": incoming.to_dict()})
    adapter = BigboxAdapter(
        post_json=lambda _url, _payload: {
            "selected_agent": "knowledge_agent",
            "task_type": "knowledge",
            "final_result": {"result": "你好，我在线"},
        }
    )

    handled = Connector(relay, adapter, key).process_once()

    assert handled is True
    assert relay.heartbeats == 1
    assert relay.acknowledged == [incoming.message_id]
    returned = EncryptedEnvelope.from_dict(relay.published[0])
    assert decrypt_payload(key, returned) == {
        "type": "text",
        "text": "你好，我在线",
        "agent": "knowledge_agent",
        "task_type": "knowledge",
        "in_reply_to": incoming.message_id,
    }


def test_connector_releases_queue_and_reports_when_bigbox_fails():
    key = generate_key()
    incoming = encrypt_payload(
        key,
        {"type": "text", "text": "你好"},
        sender="phone",
        recipient="computer",
    )
    relay = FakeRelay({"envelope": incoming.to_dict()})

    def fail(_url, _payload):
        raise RuntimeError("offline")

    adapter = BigboxAdapter(post_json=fail)

    assert Connector(relay, adapter, key).process_once() is True

    assert relay.acknowledged == [incoming.message_id]
    returned = EncryptedEnvelope.from_dict(relay.published[0])
    payload = decrypt_payload(key, returned)
    assert payload["task_type"] == "remote_processing_failed"
    assert payload["in_reply_to"] == incoming.message_id
    assert "消息已经送达电脑" in payload["text"]


def test_connector_encrypts_structured_local_request_error_without_details():
    key = generate_key()
    incoming = encrypt_payload(
        key,
        {
            "type": "task_project_move_preview",
            "thread_id": "task-one",
            "expected_updated_at": "2026-08-12T00:00:00Z",
            "target_project_id": "project_" + "c" * 32,
            "target_project_host_id": "host_" + "d" * 32,
            "target_portable_key": "git_" + "e" * 64,
        },
        sender="phone",
        recipient="computer",
    )
    relay = FakeRelay({"envelope": incoming.to_dict()})

    def fail(_url, _payload):
        raise LocalApiError(
            422,
            code="project_binding_required",
            message="Select and confirm a local checkout before moving the task",
        )

    assert Connector(relay, BigboxAdapter(post_json=fail), key).process_once() is True

    returned = EncryptedEnvelope.from_dict(relay.published[0])
    payload = decrypt_payload(key, returned)
    assert payload == {
        "type": "request_error",
        "status": 422,
        "code": "project_binding_required",
        "message": "Select and confirm a local checkout before moving the task",
        "in_reply_to": incoming.message_id,
    }
    assert relay.acknowledged == [incoming.message_id]


def test_connector_heartbeat_continues_while_bigbox_is_busy():
    key = generate_key()
    incoming = encrypt_payload(
        key,
        {"type": "text", "text": "执行长任务"},
        sender="phone",
        recipient="computer",
    )
    relay = FakeRelay({"envelope": incoming.to_dict()})
    entered = threading.Event()
    release = threading.Event()
    stopped = threading.Event()

    def slow_post(_url, _payload):
        entered.set()
        release.wait(timeout=2)
        return {
            "selected_agent": "work_agent",
            "task_type": "work",
            "final_result": {"result": "完成"},
        }

    connector = Connector(relay, BigboxAdapter(post_json=slow_post), key)
    worker = threading.Thread(
        target=connector.run_forever,
        kwargs={
            "stop_event": stopped,
            "poll_seconds": 0.01,
            "heartbeat_seconds": 0.02,
        },
    )
    worker.start()
    assert entered.wait(timeout=1)
    time.sleep(0.08)
    assert relay.heartbeats >= 3
    release.set()
    stopped.set()
    worker.join(timeout=1)
    assert not worker.is_alive()


def test_connector_stream_decrypts_blob_attachment_and_deletes_after_reply(tmp_path):
    key = generate_key()
    source = tmp_path / "phone-note.md"
    encrypted = tmp_path / "phone-note.blob"
    source.write_text("# 手机记录\n这是一个大文件链路测试。", encoding="utf-8")
    file_metadata = encrypt_file(key, source, encrypted)
    incoming = encrypt_payload(
        key,
        {
            "type": "blob_attachment",
            "blob_id": "blob-123",
            "nonce": file_metadata["nonce"],
            "filename": source.name,
            "content_type": "text/markdown",
            "text": "存入知识库并总结",
        },
        sender="phone",
        recipient="computer",
    )
    relay = FakeRelay({"envelope": incoming.to_dict()})
    relay.blob_source = encrypted
    calls = []

    def post(url, payload):
        calls.append((url, payload))
        if url.endswith("/api/attachments/local"):
            assert Path(payload["path"]).read_text(encoding="utf-8") == source.read_text(
                encoding="utf-8"
            )
            return {"id": "b" * 32}
        return {
            "routing": {"selected_agent": "knowledge_agent", "task_type": "knowledge"},
            "output": {"result": "已完成"},
        }

    handled = Connector(
        relay,
        BigboxAdapter(post_json=post),
        key,
        download_dir=tmp_path / "downloads",
    ).process_once()

    assert handled is True
    assert calls[0][0].endswith("/api/attachments/local")
    assert relay.acknowledged == [incoming.message_id]
    assert relay.deleted_blobs == ["blob-123"]
    assert list((tmp_path / "downloads").iterdir()) == []


def test_remote_connector_is_disabled_without_private_config(tmp_path):
    assert (
        start_remote_connector(
            "http://127.0.0.1:8000",
            tmp_path / "missing.env",
        )
        is None
    )

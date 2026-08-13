import asyncio
import base64
import json
import subprocess
import sys
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import ClassVar

from ag_ui.core import RunAgentInput
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage
from starlette.requests import Request

from capabilities.manager import CapabilityManager
from config.settings import Settings
from core.approval import ApprovalRequest
from core.final_response import FinalResponseComposer
from core.graph import AgentGraph
from tools.interaction import InteractionSpec
from web.app import create_app


def make_client(tmp_path):
    settings = Settings(
        _env_file=None,
        llm_provider="local",
        memory_backend="local",
        bigbox_memory_dir=tmp_path / "data",
        goal_continuation_enabled=False,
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
        plugin_roots=[],
        managed_plugin_root=tmp_path / "plugins",
    )
    return TestClient(
        create_app(
            settings,
            env_path=tmp_path / ".env",
            capability_manager=capabilities,
        )
    )


def make_plugin_source(tmp_path: Path) -> Path:
    source = tmp_path / "source-plugin"
    manifest = source / ".codex-plugin"
    skill = source / "skills" / "web-plugin-skill"
    manifest.mkdir(parents=True)
    skill.mkdir(parents=True)
    (manifest / "plugin.json").write_text(
        json.dumps(
            {
                "name": "Web Plugin",
                "version": "1.0.0",
                "description": "API lifecycle fixture",
                "skills": "./skills/",
            }
        ),
        encoding="utf-8",
    )
    (skill / "SKILL.md").write_text(
        "---\nname: Web Plugin Skill\ndescription: Plugin skill\n---\n",
        encoding="utf-8",
    )
    return source


def make_project_move_client(tmp_path):
    workspace = tmp_path / "workspace"
    source = workspace / "source-project"
    target = workspace / "target-project"
    for project in (workspace, source, target):
        project.mkdir(parents=True, exist_ok=True)
        (project / "package.json").write_text("{}", encoding="utf-8")
    settings = Settings(
        _env_file=None,
        llm_provider="local",
        memory_backend="local",
        bigbox_memory_dir=tmp_path / "move-data",
        agent_workspace=workspace,
        goal_continuation_enabled=False,
    )
    capabilities = CapabilityManager(
        tmp_path / "move-capabilities.json",
        skill_roots=[],
        runtime_workspace=workspace,
        plugin_roots=[],
        managed_plugin_root=tmp_path / "move-plugins",
    )
    return TestClient(
        create_app(
            settings,
            env_path=tmp_path / ".move-env",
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
    assert status.json()["goal_handoff_recovery"] == {
        "recovered": 0,
        "conflicts": 0,
        "invalid": 0,
    }
    assert status.json()["workspace"]
    assert "qwen_api_key" not in status.text


def test_project_move_api_rebinds_authoritative_session_and_is_retry_safe(tmp_path):
    with make_project_move_client(tmp_path) as client:
        projects = client.get("/api/projects").json()["items"]
        source = next(item for item in projects if item["name"] == "source-project")
        target = next(item for item in projects if item["name"] == "target-project")
        sessions = client.app.state.container.runtime.context_engine.sessions
        saved = sessions.save(
            "move-api-thread",
            [{"id": "one", "role": "user", "content": "preserve this"}],
            {
                "task_type": "code",
                "agent": "work_agent",
                "project_context": {
                    **source,
                    "project_name": source["name"],
                    "project_path": source["path"],
                    "relative_path": ".",
                    "selected_files": ["package.json"],
                },
            },
        )
        move_id = "project_move_" + "c" * 32
        body = {
            "move_id": move_id,
            "expected_updated_at": saved["updated_at"],
            "target_project_path": target["path"],
            "target_project_id": target["project_id"],
            "target_project_host_id": target["project_host_id"],
            "target_portable_key": target["portable_key"],
            "unbind": False,
            "confirmed": True,
        }

        response = client.post("/api/sessions/move-api-thread/project-move", json=body)
        retry = client.post("/api/sessions/move-api-thread/project-move", json=body)
        stale = client.post(
            "/api/sessions/move-api-thread/project-move",
            json={
                **body,
                "move_id": "project_move_" + "d" * 32,
                "target_project_path": source["path"],
                "target_project_id": source["project_id"],
                "target_project_host_id": source["project_host_id"],
                "target_portable_key": source["portable_key"],
            },
        )
        moved = sessions.load("move-api-thread")

    assert response.status_code == 200
    assert response.json()["changed"] is True
    assert retry.status_code == 200
    assert retry.json()["changed"] is False
    assert stale.status_code == 409
    assert stale.json()["detail"]["code"] == "revision_conflict"
    assert moved["messages"][0]["content"] == "preserve this"
    assert moved["state"]["project_context"]["project_id"] == target["project_id"]
    assert moved["state"]["project_context"]["selected_files"] == []
    assert moved["metadata"]["collaboration_mode"] == "plan"
    assert moved["metadata"]["task_permissions"]["roots"] == []


def test_project_move_api_reports_busy_and_unfinished_goal(tmp_path):
    with make_project_move_client(tmp_path) as client:
        projects = client.get("/api/projects").json()["items"]
        source = next(item for item in projects if item["name"] == "source-project")
        target = next(item for item in projects if item["name"] == "target-project")
        runtime = client.app.state.container.runtime
        sessions = runtime.context_engine.sessions
        target_body = {
            "move_id": "project_move_" + "e" * 32,
            "target_project_id": target["project_id"],
            "target_project_host_id": target["project_host_id"],
            "target_portable_key": target["portable_key"],
            "unbind": False,
            "confirmed": True,
        }
        for thread_id in ("busy-move", "goal-move"):
            saved = sessions.save(
                thread_id,
                [],
                {"project_context": {**source, "project_path": source["path"]}},
            )
            if thread_id == "busy-move":
                busy_revision = saved["updated_at"]
            else:
                goal_revision = saved["updated_at"]
        client.app.state.message_queue.begin_run("busy-move")
        busy = client.post(
            "/api/sessions/busy-move/project-move",
            json={**target_body, "expected_updated_at": busy_revision},
        )
        client.app.state.message_queue.finish_run("busy-move")
        runtime.goal_store.create("goal-move", "Finish before moving")
        goal = client.post(
            "/api/sessions/goal-move/project-move",
            json={
                **target_body,
                "move_id": "project_move_" + "f" * 32,
                "expected_updated_at": goal_revision,
            },
        )

    assert busy.status_code == 409
    assert busy.json()["detail"]["code"] == "task_busy"
    assert goal.status_code == 409
    assert goal.json()["detail"]["code"] == "linked_goal"


def test_project_move_preview_and_reviewed_linked_migration(tmp_path):
    with make_project_move_client(tmp_path) as client:
        projects = client.get("/api/projects").json()["items"]
        source = next(item for item in projects if item["name"] == "source-project")
        target = next(item for item in projects if item["name"] == "target-project")
        runtime = client.app.state.container.runtime
        sessions = runtime.context_engine.sessions
        source_context = {
            "project_id": source["project_id"],
            "project_path": source["path"],
            "project_host_id": source["project_host_id"],
            "portable_key": source["portable_key"],
            "relative_path": ".",
            "selected_files": [],
        }
        saved = sessions.save(
            "linked-move",
            [{"id": "one", "role": "user", "content": "keep linked task"}],
            {"project_context": source_context},
        )
        goal = runtime.goal_store.create("linked-move", "跨项目继续目标")
        automation = client.app.state.container.automation_store.create(
            name="跨项目自动任务",
            prompt="继续执行",
            thread_id="linked-move",
            schedule={"kind": "interval", "every": 1, "unit": "hours"},
            timezone="Asia/Shanghai",
            project_context=source_context,
        )
        target_fields = {
            "expected_updated_at": saved["updated_at"],
            "target_project_id": target["project_id"],
            "target_project_host_id": target["project_host_id"],
            "target_portable_key": target["portable_key"],
            "unbind": False,
        }
        preview = client.post(
            "/api/sessions/linked-move/project-move/preview",
            json=target_fields,
        )
        move_id = "project_move_" + "9" * 32
        execute_body = {
            **target_fields,
            "move_id": move_id,
            "semantic_restart_goal": True,
            "retarget_automations": True,
            "remove_clean_worktrees": False,
            "confirmed": True,
        }
        executed = client.post(
            "/api/sessions/linked-move/project-move",
            json=execute_body,
        )
        moved_goal = runtime.goal_store.unfinished("linked-move")
        moved_automation = client.app.state.container.automation_store.get(
            automation["automation_id"]
        )
        goal_revision = moved_goal["revision"]
        retry = client.post(
            "/api/sessions/linked-move/project-move",
            json=execute_body,
        )
        retry_goal_revision = runtime.goal_store.unfinished("linked-move")["revision"]

    assert preview.status_code == 200
    assert preview.json()["goal"]["goal_id"] == goal["goal_id"]
    assert preview.json()["automations"][0]["automation_id"] == automation["automation_id"]
    assert preview.json()["required_options"] == {
        "semantic_restart_goal": True,
        "retarget_automations": True,
        "remove_clean_worktrees": False,
    }
    assert preview.json()["has_unsafe_blockers"] is False
    assert executed.status_code == 200
    assert executed.json()["linked"]["goal_semantic_restart"] is True
    assert executed.json()["linked"]["finalized_automations"] == [
        automation["automation_id"]
    ]
    assert moved_goal["status"] == "paused"
    assert moved_goal["project_move_id"] == move_id
    assert moved_automation["status"] == "active"
    assert moved_automation["project_context"]["project_id"] == target["project_id"]
    assert retry.status_code == 200
    assert retry.json()["changed"] is False
    assert retry_goal_revision == goal_revision


def test_project_move_preview_exposes_dirty_worktree_as_unsafe(
    tmp_path,
    monkeypatch,
):
    with make_project_move_client(tmp_path) as client:
        projects = client.get("/api/projects").json()["items"]
        source = next(item for item in projects if item["name"] == "source-project")
        target = next(item for item in projects if item["name"] == "target-project")
        sessions = client.app.state.container.runtime.context_engine.sessions
        saved = sessions.save(
            "dirty-worktree-move",
            [],
            {"project_context": {"project_id": source["project_id"]}},
        )
        monkeypatch.setattr(
            client.app.state.container.worktree_manager,
            "list",
            lambda owner_id=None: [
                {
                    "worktree_id": "worktree_dirty",
                    "owner_type": "task",
                    "status": "active",
                    "dirty": True,
                    "branch": "bigbox/task-dirty",
                }
            ],
        )
        body = {
            "expected_updated_at": saved["updated_at"],
            "target_project_id": target["project_id"],
            "target_project_host_id": target["project_host_id"],
            "target_portable_key": target["portable_key"],
            "unbind": False,
        }
        preview = client.post(
            "/api/sessions/dirty-worktree-move/project-move/preview",
            json=body,
        )
        execute = client.post(
            "/api/sessions/dirty-worktree-move/project-move",
            json={
                **body,
                "move_id": "project_move_" + "8" * 32,
                "remove_clean_worktrees": True,
                "confirmed": True,
            },
        )

    assert preview.status_code == 200
    assert preview.json()["has_unsafe_blockers"] is True
    assert preview.json()["worktrees"][0]["dirty"] is True
    assert preview.json()["worktrees"][0]["can_remove_preserving_branch"] is False
    assert execute.status_code == 409
    assert execute.json()["detail"]["code"] == "unsafe_worktrees"


def test_interaction_evidence_api_returns_receipts_not_raw_content(tmp_path):
    with make_client(tmp_path) as client:
        evidence = client.app.state.container.runtime.interaction_evidence.record(
            run_id="browser-run",
            tool_call_id="snapshot-1",
            tool_name="browser_snapshot",
            spec=InteractionSpec("browser", "observe", "snapshot"),
            arguments={"url": "https://example.com/private"},
            result={"output": "private page marker"},
            success=True,
            approval="not_required",
            action_id=None,
            observation_id_before=None,
        )
        listed = client.get("/api/runs/browser-run/interactions")
        fetched = client.get(f"/api/interactions/{evidence['evidence_id']}")
        missing = client.get("/api/interactions/missing")

    assert listed.json()["count"] == 1
    assert fetched.json()["kind"] == "observe"
    assert "private page marker" not in listed.text
    assert "example.com/private" not in listed.text
    assert missing.status_code == 404


def test_chat_runs_graph_and_history_records_it(tmp_path):
    with make_client(tmp_path) as client:
        response = client.post(
            "/api/chat",
            json={
                "message": "帮我制定一个AI创业计划",
                "quote": {
                    "message_id": "assistant-before",
                    "snippet": "先明确目标用户",
                },
            },
        )
        history = client.get("/api/history")
        saved = client.app.state.container.runtime.context_engine.sessions.load(
            "remote-mobile"
        )

    assert response.status_code == 200
    assert response.json()["routing"]["selected_agent"] == "creative_agent"
    assert response.json()["output"]["status"] == "success"
    assert history.json()["count"] == 1
    assert history.json()["items"][0]["user_input"] == "帮我制定一个AI创业计划"
    assert saved["messages"][0]["quote"] == {
        "message_id": "assistant-before",
        "snippet": "先明确目标用户",
    }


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


def test_session_metadata_can_be_renamed_pinned_archived_and_restored(tmp_path):
    with make_client(tmp_path) as client:
        client.post(
            "/api/chat",
            json={"message": "Manage this task", "thread_id": "managed-thread"},
        )

        renamed = client.patch(
            "/api/sessions/managed-thread",
            json={"title": "Release checklist", "pinned": True},
        )
        archived = client.patch(
            "/api/sessions/managed-thread",
            json={"archived": True},
        )
        normal_history = client.get("/api/history")
        archived_history = client.get("/api/history?include_archived=true")
        restored = client.patch(
            "/api/sessions/managed-thread",
            json={"archived": False},
        )

    assert renamed.status_code == 200
    assert renamed.json()["metadata"]["title"] == "Release checklist"
    assert renamed.json()["metadata"]["pinned"] is True
    assert archived.json()["metadata"]["archived"] is True
    assert normal_history.json()["items"] == []
    assert archived_history.json()["items"][0]["title"] == "Release checklist"
    assert archived_history.json()["items"][0]["archived"] is True
    assert restored.json()["metadata"]["archived"] is False


def test_history_pages_more_than_one_hundred_indexed_tasks_without_full_load(
    monkeypatch,
    tmp_path,
):
    with make_client(tmp_path) as client:
        sessions = client.app.state.container.runtime.context_engine.sessions
        for index in range(125):
            sessions.save(
                f"paged-task-{index:03d}",
                [{"role": "user", "content": f"task {index:03d}"}],
                {},
            )
        monkeypatch.setattr(
            sessions,
            "list_sessions",
            lambda: (_ for _ in ()).throw(AssertionError("full Session scan")),
        )
        monkeypatch.setattr(
            sessions,
            "_load_unlocked",
            lambda _thread_id: (_ for _ in ()).throw(AssertionError("full Session load")),
        )

        first = client.get("/api/history?limit=50&offset=0").json()
        second = client.get("/api/history?limit=50&offset=50").json()
        third = client.get("/api/history?limit=50&offset=100").json()
        searched = client.get("/api/history?query=task%20003&limit=10").json()

    combined = [*first["items"], *second["items"], *third["items"]]
    assert {key: first[key] for key in ("count", "total", "limit", "offset", "has_more")} == {
        "count": 50,
        "total": 125,
        "limit": 50,
        "offset": 0,
        "has_more": True,
    }
    assert second["count"] == 50
    assert second["has_more"] is True
    assert third["count"] == 25
    assert third["has_more"] is False
    assert len({item["thread_id"] for item in combined}) == 125
    assert [item["thread_id"] for item in searched["items"]] == ["paged-task-003"]
    assert searched["query"] == "task 003"


def test_history_archived_only_pages_do_not_resurface_memory_rows(tmp_path):
    with make_client(tmp_path) as client:
        sessions = client.app.state.container.runtime.context_engine.sessions
        sessions.save("active-indexed", [{"role": "user", "content": "active"}], {})
        sessions.save("archived-indexed", [{"role": "user", "content": "archived"}], {})
        sessions.update_metadata("archived-indexed", archived=True)

        archived = client.get("/api/history?archived_only=true&limit=10").json()

    assert [item["thread_id"] for item in archived["items"]] == ["archived-indexed"]
    assert archived["total"] == 1


def test_sidebar_reorder_api_persists_complete_lane_across_history_pages(tmp_path):
    with make_client(tmp_path) as client:
        sessions = client.app.state.container.runtime.context_engine.sessions
        project = {"project_context": {"project_id": "project_sidebar"}}
        for index in range(60):
            sessions.save(
                f"ordered-task-{index:03d}",
                [{"role": "user", "content": f"ordered {index:03d}"}],
                project,
            )
        sessions.save(
            "different-project",
            [{"role": "user", "content": "different"}],
            {"project_context": {"project_id": "project_other"}},
        )

        moved = client.post(
            "/api/sessions/ordered-task-000/sidebar-order",
            json={"before_thread_id": "ordered-task-059"},
        )
        retry = client.post(
            "/api/sessions/ordered-task-000/sidebar-order",
            json={"before_thread_id": "ordered-task-059"},
        )
        first_page = client.get("/api/history?limit=50&offset=0").json()
        second_page = client.get("/api/history?limit=50&offset=50").json()
        missing_anchor = client.post(
            "/api/sessions/ordered-task-000/sidebar-order",
            json={},
        )
        self_anchor = client.post(
            "/api/sessions/ordered-task-000/sidebar-order",
            json={"after_thread_id": "ordered-task-000"},
        )
        cross_lane = client.post(
            "/api/sessions/ordered-task-000/sidebar-order",
            json={"before_thread_id": "different-project"},
        )

    ordered_ids = [
        item["thread_id"]
        for item in [*first_page["items"], *second_page["items"]]
        if item["thread_id"].startswith("ordered-task-")
    ]
    assert moved.status_code == 200
    assert moved.json()["sidebar_order"] == 0
    assert retry.status_code == 200
    assert ordered_ids[:3] == [
        "ordered-task-000",
        "ordered-task-059",
        "ordered-task-058",
    ]
    assert len(ordered_ids) == 60
    assert missing_anchor.status_code == 422
    assert self_anchor.status_code == 409
    assert cross_lane.status_code == 409


def test_goal_api_controls_persist_and_history_projects_active_goal(tmp_path):
    with make_client(tmp_path) as client:
        created = client.post(
            "/api/threads/goal-thread/goal",
            json={
                "objective": "完成完整逻辑",
                "success_criteria": ["全量测试通过"],
                "constraints": ["不扩大权限"],
            },
        )
        paused = client.patch(
            "/api/threads/goal-thread/goal", json={"action": "pause"}
        )
        edited = client.patch(
            "/api/threads/goal-thread/goal",
            json={"action": "edit", "objective": "完成完整逻辑和功能"},
        )
        resumed = client.patch(
            "/api/threads/goal-thread/goal", json={"action": "resume"}
        )
        client.post(
            "/api/chat",
            json={"message": "继续", "thread_id": "goal-thread"},
        )
        history = client.get("/api/history")
        events = client.get("/api/threads/goal-thread/goal/events")

    assert created.status_code == 201
    assert paused.json()["status"] == "paused"
    assert edited.json()["objective"] == "完成完整逻辑和功能"
    assert resumed.json()["status"] == "active"
    assert history.json()["items"][0]["goal"]["status"] == "active"
    event_types = [event["event_type"] for event in events.json()["events"]]
    assert "run_recorded" in event_types
    assert event_types[-1] == "completion_audited"


def test_goal_api_rejects_duplicate_and_invalid_transitions(tmp_path):
    with make_client(tmp_path) as client:
        client.post(
            "/api/threads/goal-thread/goal", json={"objective": "第一个目标"}
        )
        duplicate = client.post(
            "/api/threads/goal-thread/goal", json={"objective": "第二个目标"}
        )
        invalid_resume = client.patch(
            "/api/threads/goal-thread/goal", json={"action": "resume"}
        )
        empty_edit = client.patch(
            "/api/threads/goal-thread/goal", json={"action": "edit"}
        )
        cleared = client.patch(
            "/api/threads/goal-thread/goal", json={"action": "clear"}
        )

    assert duplicate.status_code == 409
    assert invalid_resume.status_code == 409
    assert empty_edit.status_code == 422
    assert cleared.json()["status"] == "cleared"


class _FakeWakeRecorder:
    instances: ClassVar[list["_FakeWakeRecorder"]] = []

    def __init__(self, *_args, **_kwargs):
        self.reconciled: list = []
        self.enabled_with: list = []
        _FakeWakeRecorder.instances.append(self)

    def status(self):
        return {"enabled": False, "state": "not_registered"}

    def reconcile(self, next_wake_at=None):
        self.reconciled.append(next_wake_at)
        return self.status()

    def set_enabled(self, enabled, *, next_wake_at=None):
        self.enabled_with.append(next_wake_at)
        return {"enabled": enabled, "next_wake_at": next_wake_at}


def test_goal_cadence_api_and_wake_reconciliation(tmp_path, monkeypatch):
    _FakeWakeRecorder.instances = []
    monkeypatch.setattr("web.app.WindowsAutomationWake", _FakeWakeRecorder)
    with make_client(tmp_path) as client:
        created = client.post(
            "/api/threads/cadence-thread/goal",
            json={
                "objective": "持续推进",
                "continuation_interval_seconds": 120,
                "quiet_hours": {"start": "23:00", "end": "07:00"},
                "max_consecutive_rounds": 10,
                "max_daily_rounds": 5,
                "pause_conditions": ["on_blocked"],
            },
        )
        configured = client.patch(
            "/api/threads/cadence-thread/goal",
            json={"action": "configure", "continuation_interval_seconds": 60},
        )
        cleared_field = client.patch(
            "/api/threads/cadence-thread/goal",
            json={
                "action": "configure",
                "quiet_hours": None,
                "pause_conditions": None,
            },
        )
        invalid = client.patch(
            "/api/threads/cadence-thread/goal",
            json={
                "action": "configure",
                "quiet_hours": {"start": "25:00", "end": "07:00"},
            },
        )
        enabled = client.put("/api/automation-wake", json={"enabled": True})

    assert created.status_code == 201
    body = created.json()
    assert body["continuation_interval_seconds"] == 120.0
    assert body["quiet_hours"] == {"start": "23:00", "end": "07:00"}
    assert body["max_consecutive_rounds"] == 10
    assert body["max_daily_rounds"] == 5
    assert body["pause_conditions"] == ["on_blocked"]
    assert configured.json()["revision"] == body["revision"] + 1
    assert configured.json()["continuation_interval_seconds"] == 60.0
    # Fields absent from the configure payload stay unchanged.
    assert configured.json()["max_daily_rounds"] == 5
    assert configured.json()["quiet_hours"] == {"start": "23:00", "end": "07:00"}
    # Explicit null clears a cadence field.
    assert cleared_field.json()["quiet_hours"] is None
    assert cleared_field.json()["pause_conditions"] is None
    assert invalid.status_code == 422
    # Goal create/configure recomputed the combined OS wake time.
    wake = _FakeWakeRecorder.instances[0]
    assert len(wake.reconciled) >= 3
    assert datetime.fromisoformat(body["next_continue_at"]) in wake.reconciled
    # Enabling the wake registers the earliest of Automation and Goal times.
    assert enabled.status_code == 200
    assert wake.enabled_with[-1] == datetime.fromisoformat(
        cleared_field.json()["next_continue_at"]
    )


def test_goal_pause_cancels_its_claimed_background_run(tmp_path):
    with make_client(tmp_path) as client:
        created = client.post(
            "/api/threads/cancel-goal/goal",
            json={"objective": "持续推进", "auto_continue": True},
        ).json()
        store = client.app.state.container.runtime.goal_store
        claimed = store.claim_due_continuations(
            now=datetime.now(UTC) + timedelta(seconds=10)
        )[0]
        cancellation = threading.Event()
        client.app.state.container.run_registry.register(
            claimed["continuation_run_id"], cancellation
        )

        paused = client.patch(
            "/api/threads/cancel-goal/goal",
            json={"action": "pause"},
        )

        assert paused.status_code == 200
        assert paused.json()["goal_id"] == created["goal_id"]
        assert paused.json()["status"] == "paused"
        assert paused.json()["continuation_run_id"] is None
        assert cancellation.is_set()
        client.app.state.container.run_registry.pop(claimed["continuation_run_id"])


def test_subagent_message_and_cancel_api_use_durable_child_state(tmp_path):
    with make_client(tmp_path) as client:
        store = client.app.state.container.runtime.subagent_store
        child = store.create(
            logical_id="api-child",
            thread_id="api-thread",
            parent_run_id="api-run",
            agent="work_agent",
            task_type="work",
            request="执行子任务",
            authority={},
        )
        sent = client.post(
            f"/api/subagents/{child['subagent_id']}/messages",
            json={"text": "补充验收证据"},
        )
        cancelled = client.patch(
            f"/api/subagents/{child['subagent_id']}",
            json={"action": "cancel"},
        )
        rejected = client.post(
            f"/api/subagents/{child['subagent_id']}/messages",
            json={"text": "终态后不能发送"},
        )

    assert sent.status_code == 201
    assert sent.json()["kind"] == "instruction"
    assert sent.json()["consumed_at"] is None
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "cancelled"
    assert rejected.status_code == 409


def test_scheduled_task_manual_run_uses_thread_and_creates_notification(tmp_path):
    with make_client(tmp_path) as client:
        workspace = client.get("/api/capabilities").json()["runtime_workspace"]
        task_policy = client.put(
            "/api/sessions/scheduled-thread/permissions",
            json={
                "roots": [workspace],
                "denied_paths": ["private/**"],
            },
        ).json()["metadata"]["task_permissions"]
        created = client.post(
            "/api/automations",
            json={
                "name": "项目检查",
                "prompt": "检查当前项目状态",
                "thread_id": "scheduled-thread",
                "schedule": {"kind": "once", "at": "2099-08-11T10:00:00+08:00"},
                "timezone": "Asia/Shanghai",
                "archive_on_success": True,
            },
        )
        automation_id = created.json()["automation_id"]
        executed = client.post(f"/api/automations/{automation_id}/run")
        runs = client.get(f"/api/automations/{automation_id}/runs")
        notifications = client.get("/api/notifications?unread_only=true")
        session = client.get("/api/sessions/scheduled-thread")
        notification_id = notifications.json()["items"][0]["notification_id"]
        read = client.post(f"/api/notifications/{notification_id}/read")

    assert created.status_code == 201
    assert executed.status_code == 200
    assert runs.json()["items"][0]["status"] == "succeeded"
    assert runs.json()["items"][0]["trigger_kind"] == "manual"
    assert runs.json()["items"][0]["archive_status"] == "not_requested"
    assert session.json()["metadata"]["archived"] is False
    assert session.json()["messages"][0]["automation_id"] == automation_id
    assert session.json()["state"]["task_permissions"]["revision"] == task_policy[
        "revision"
    ]
    assert notifications.json()["items"][0]["level"] == "success"
    assert read.json()["read"] is True


def test_manual_run_only_executes_requested_automation(tmp_path):
    with make_client(tmp_path) as client:
        first = client.post(
            "/api/automations",
            json={
                "name": "requested", "prompt": "run requested",
                "thread_id": "requested-thread",
                "schedule": {"kind": "once", "at": "2099-08-11T10:00:00+08:00"},
                "timezone": "Asia/Shanghai",
            },
        ).json()
        other = client.post(
            "/api/automations",
            json={
                "name": "other", "prompt": "must not run",
                "thread_id": "other-thread",
                "schedule": {"kind": "once", "at": "2099-08-11T10:00:00+08:00"},
                "timezone": "Asia/Shanghai",
            },
        ).json()
        store = client.app.state.container.automation_store
        store.trigger_now(other["automation_id"])
        response = client.post(f"/api/automations/{first['automation_id']}/run")
        first_runs = store.runs(first["automation_id"])
        other_runs = store.runs(other["automation_id"])

    assert response.status_code == 200
    assert len(first_runs) == 1
    assert other_runs == []


def test_automation_wake_api_reports_and_applies_explicit_choice(monkeypatch, tmp_path):
    calls = []
    with make_client(tmp_path) as client:
        service = client.app.state.automation_wake
        monkeypatch.setattr(
            service,
            "status",
            lambda: {
                "supported": True,
                "enabled": False,
                "state": "not_registered",
                "task_name": "Bigbox AI Agent Automation Wake",
                "next_wake_at": None,
                "wake_to_run": False,
                "command_matches": False,
                "reason_code": "task_not_found",
            },
        )
        monkeypatch.setattr(
            service,
            "set_enabled",
            lambda enabled, **_kwargs: calls.append(enabled) or {
                "supported": True,
                "enabled": enabled,
                "state": "registered" if enabled else "not_registered",
                "task_name": "Bigbox AI Agent Automation Wake",
                "next_wake_at": None,
                "wake_to_run": enabled,
                "command_matches": enabled,
                "reason_code": "registered" if enabled else "task_not_found",
            },
        )

        status = client.get("/api/automation-wake")
        enabled = client.put("/api/automation-wake", json={"enabled": True})

    assert status.status_code == 200
    assert status.json()["enabled"] is False
    assert enabled.status_code == 200
    assert enabled.json()["enabled"] is True
    assert calls == [True]


def test_automation_changes_reconcile_os_wake_with_earliest_time(monkeypatch, tmp_path):
    calls = []
    with make_client(tmp_path) as client:
        service = client.app.state.automation_wake
        monkeypatch.setattr(
            service, "reconcile", lambda next_wake_at: calls.append(next_wake_at)
        )
        store = client.app.state.container.automation_store

        created = client.post(
            "/api/automations",
            json={
                "name": "wake reconcile", "prompt": "recalc",
                "thread_id": "wake-reconcile-thread",
                "schedule": {"kind": "once", "at": "2099-08-11T10:00:00+08:00"},
                "timezone": "Asia/Shanghai",
            },
        )
        assert created.status_code == 201
        automation_id = created.json()["automation_id"]
        assert calls and calls[-1] == store.next_wake_at() is not None

        paused = client.patch(
            f"/api/automations/{automation_id}", json={"enabled": False}
        )
        assert paused.status_code == 200
        assert calls[-1] is None

        resumed = client.patch(
            f"/api/automations/{automation_id}", json={"enabled": True}
        )
        assert resumed.status_code == 200
        assert calls[-1] == store.next_wake_at() is not None

        updated = client.put(
            f"/api/automations/{automation_id}",
            json={"schedule": {"kind": "once", "at": "2099-08-12T10:00:00+08:00"}},
        )
        assert updated.status_code == 200
        assert calls[-1] == store.next_wake_at() is not None

        deleted = client.delete(f"/api/automations/{automation_id}")
        assert deleted.status_code == 204
        assert calls[-1] is None


def test_automation_wake_refresh_failure_still_saves_automation(monkeypatch, tmp_path):
    def fail_reconcile(_next_wake_at):
        raise RuntimeError("Task Scheduler unavailable")

    with make_client(tmp_path) as client:
        service = client.app.state.automation_wake
        monkeypatch.setattr(service, "reconcile", fail_reconcile)
        created = client.post(
            "/api/automations",
            json={
                "name": "refresh failure", "prompt": "still saved",
                "thread_id": "wake-refresh-failure-thread",
                "schedule": {"kind": "once", "at": "2099-08-11T10:00:00+08:00"},
                "timezone": "Asia/Shanghai",
            },
        )

    assert created.status_code == 201
    assert created.json()["automation_id"]


def test_scheduled_task_can_pause_resume_and_delete(tmp_path):
    with make_client(tmp_path) as client:
        created = client.post(
            "/api/automations",
            json={
                "name": "日报",
                "prompt": "生成日报",
                "thread_id": "daily-thread",
                "schedule": {"kind": "daily", "time": "09:00"},
                "timezone": "Asia/Shanghai",
                "missed_run_policy": "catch_up",
                "missed_grace_seconds": 600,
                "max_catch_up_runs": 4,
            },
        ).json()
        automation_id = created["automation_id"]
        edited = client.put(
            f"/api/automations/{automation_id}",
            json={
                "name": "工作日报",
                "prompt": "生成工作日报并检查遗漏",
                "schedule": {"kind": "daily", "time": "10:00"},
                "missed_run_policy": "skip",
                "missed_grace_seconds": 900,
            },
        )
        paused = client.patch(
            f"/api/automations/{automation_id}", json={"enabled": False}
        )
        resumed = client.patch(
            f"/api/automations/{automation_id}", json={"enabled": True}
        )
        listed = client.get("/api/automations")
        deleted = client.delete(f"/api/automations/{automation_id}")
        missing = client.patch(
            f"/api/automations/{automation_id}", json={"enabled": False}
        )

    assert paused.json()["status"] == "paused"
    assert edited.json()["name"] == "工作日报"
    assert edited.json()["schedule"]["time"] == "10:00"
    assert edited.json()["missed_run_policy"] == "skip"
    assert edited.json()["missed_grace_seconds"] == 900
    assert created["missed_run_policy"] == "catch_up"
    assert created["max_catch_up_runs"] == 4
    assert resumed.json()["status"] == "active"
    assert listed.json()["count"] == 1
    assert deleted.status_code == 204
    assert missing.status_code == 404


def test_scheduled_task_runs_in_managed_worktree_and_preserves_source(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "config", "user.email", "test@example.com"],
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(repo), "config", "user.name", "Bigbox Test"],
        check=True,
    )
    (repo / "source.txt").write_text("source\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "source.txt"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-qm", "initial"], check=True)
    settings = Settings(
        _env_file=None,
        llm_provider="local",
        memory_backend="local",
        agent_workspace=repo,
        managed_worktree_root=tmp_path / "managed-worktrees",
        bigbox_memory_dir=tmp_path / "data",
    )
    capabilities = CapabilityManager(
        tmp_path / "capabilities.json",
        skill_roots=[],
        runtime_workspace=repo,
    )
    with TestClient(
        create_app(settings, env_path=tmp_path / ".env", capability_manager=capabilities)
    ) as client:
        created = client.post(
            "/api/automations",
            json={
                "name": "隔离检查",
                "prompt": "检查项目文件",
                "thread_id": "worktree-automation",
                "schedule": {"kind": "once", "at": "2099-08-11T10:00:00+08:00"},
                "timezone": "Asia/Shanghai",
                "project_context": {"project_path": str(repo)},
                "run_in_worktree": True,
            },
        ).json()
        executed = client.post(f"/api/automations/{created['automation_id']}/run")
        worktrees = client.get("/api/worktrees").json()["items"]
        removed = client.delete(
            f"/api/worktrees/{worktrees[0]['worktree_id']}?delete_branch=true"
        )

    assert executed.status_code == 200
    assert worktrees[0]["owner_id"] == created["automation_id"]
    assert worktrees[0]["status"] == "active"
    assert (repo / "source.txt").read_text(encoding="utf-8") == "source\n"
    assert removed.json()["status"] == "removed"


def test_managed_worktree_git_delivery_api_is_structured_and_audited(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "config", "user.email", "test@example.com"],
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(repo), "config", "user.name", "Bigbox Test"],
        check=True,
    )
    (repo / "source.txt").write_text("source\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "source.txt"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-qm", "initial"], check=True)
    settings = Settings(
        _env_file=None,
        llm_provider="local",
        memory_backend="local",
        agent_workspace=repo,
        managed_worktree_root=tmp_path / "managed-worktrees",
        bigbox_memory_dir=tmp_path / "data",
    )
    capabilities = CapabilityManager(
        tmp_path / "capabilities.json",
        skill_roots=[],
        runtime_workspace=repo,
    )
    with TestClient(
        create_app(settings, env_path=tmp_path / ".env", capability_manager=capabilities)
    ) as client:
        created_response = client.post(
            "/api/worktrees",
            json={
                "thread_id": "delivery-thread",
                "execution_id": "delivery-run",
                "project_context": {"project_path": str(repo)},
                "base_ref": "HEAD",
            },
        )
        created = created_response.json()
        worktree = Path(created["worktree_path"])
        (worktree / "delivery.txt").write_text("evidence\n", encoding="utf-8")
        status = client.get(f"/api/worktrees/{created['worktree_id']}/status")
        escaped = client.post(
            f"/api/worktrees/{created['worktree_id']}/stage",
            json={"paths": ["../outside.txt"]},
        )
        staged = client.post(
            f"/api/worktrees/{created['worktree_id']}/stage",
            json={"paths": ["delivery.txt"]},
        )
        staged_diff = client.get(
            f"/api/worktrees/{created['worktree_id']}/diff?staged=true"
        )
        committed = client.post(
            f"/api/worktrees/{created['worktree_id']}/commit",
            json={"message": "Add delivery evidence"},
        )
        actions = client.get(f"/api/worktrees/{created['worktree_id']}/actions")

    assert created_response.status_code == 201
    assert status.json()["files"][0]["path"] == "delivery.txt"
    assert escaped.status_code == 422
    assert staged.json()["status"] == "succeeded"
    assert "delivery.txt" in staged_diff.json()["patch"]
    assert committed.json()["head"]
    assert [item["kind"] for item in actions.json()["items"]] == ["stage", "commit"]


def test_pull_request_review_update_and_merge_api_contract(tmp_path, monkeypatch):
    with make_client(tmp_path) as client:
        manager = client.app.state.container.worktree_manager
        calls = []
        status = {
            "repository": "openai/codex", "number": 42,
            "url": "https://github.com/openai/codex/pull/42", "title": "Review",
            "state": "OPEN", "draft": False, "merge_state": "CLEAN",
            "review_decision": "APPROVED", "head": "bigbox/task-demo",
            "head_oid": "a" * 40, "base": "main", "checks": [],
            "checks_passed": True, "reviews": [], "comments": [],
            "head_repository": "openai/codex", "cross_repository": False,
            "head_remote": None, "head_remote_bound": True,
            "auto_merge_requested": False, "auto_merge_method": "",
        }
        monkeypatch.setattr(
            manager, "pull_request_status",
            lambda worktree_id, remote="origin", head_remote=None: calls.append(
                ("status", worktree_id, remote, head_remote)
            ) or status,
        )
        monkeypatch.setattr(
            manager, "update_pull_request",
            lambda worktree_id, **kwargs: calls.append(("update", worktree_id, kwargs))
            or {"number": 42, "changed": True},
        )
        monkeypatch.setattr(
            manager, "merge_pull_request",
            lambda worktree_id, **kwargs: calls.append(("merge", worktree_id, kwargs))
            or {"number": 42, "state": "MERGED", "changed": True},
        )
        monkeypatch.setattr(
            manager, "update_pull_request_collaboration",
            lambda worktree_id, **kwargs: calls.append(
                ("collaboration", worktree_id, kwargs)
            ) or {"number": 42, "changed": True},
        )
        monkeypatch.setattr(
            manager, "enqueue_pull_request",
            lambda worktree_id, **kwargs: calls.append(("queue", worktree_id, kwargs))
            or {"number": 42, "queue_requested": True, "changed": True},
        )
        monkeypatch.setattr(
            manager, "dequeue_pull_request",
            lambda worktree_id, **kwargs: calls.append(("dequeue", worktree_id, kwargs))
            or {"number": 42, "queue_removed": True, "changed": True},
        )
        monkeypatch.setattr(
            manager, "update_pull_request_branch",
            lambda worktree_id, **kwargs: calls.append(("branch", worktree_id, kwargs))
            or {"number": 42, "head_oid": "b" * 40, "changed": True},
        )
        monkeypatch.setattr(
            manager, "pull_request_batch_status",
            lambda items: calls.append(("batch-status", items))
            or {"items": [], "count": 1, "succeeded": 0, "failed": 1},
        )
        monkeypatch.setattr(
            manager, "batch_update_pull_request_collaboration",
            lambda items: calls.append(("batch-collaboration", items))
            or {"items": [], "count": 1, "succeeded": 1, "failed": 0},
        )
        monkeypatch.setattr(
            manager, "update_pull_request_review_thread",
            lambda worktree_id, **kwargs: calls.append(("thread", worktree_id, kwargs))
            or {"number": 42, "resolved": kwargs["resolved"], "changed": True},
        )
        monkeypatch.setattr(
            manager, "update_pull_request_file_viewed",
            lambda worktree_id, **kwargs: calls.append(("file-viewed", worktree_id, kwargs))
            or {"number": 42, "viewed": kwargs["viewed"], "changed": True},
        )
        monkeypatch.setattr(
            manager, "retry_pull_request_merge_group_failed_jobs",
            lambda worktree_id, **kwargs: calls.append(("merge-group-retry", worktree_id, kwargs))
            or {"number": 42, "workflow_run_id": kwargs["workflow_run_id"], "accepted": True},
        )
        monkeypatch.setattr(
            manager, "pull_request_stack_plan",
            lambda items: calls.append(("stack-plan", items))
            or {"stack": {"number": 7}, "entries": [], "count": len(items)},
        )
        monkeypatch.setattr(
            manager, "refresh_pull_request_stack",
            lambda items, method="merge": calls.append(("stack-refresh", items, method))
            or {"items": [], "succeeded": 1, "failed": 0, "blocked": 0},
        )
        viewed = client.get("/api/worktrees/worktree_demo/pull-request")
        updated = client.patch(
            "/api/worktrees/worktree_demo/pull-request",
            json={
                "title": "Updated", "body": "Body", "base": "release",
                "confirmed": True,
            },
        )
        unconfirmed = client.post(
            "/api/worktrees/worktree_demo/pull-request/merge",
            json={"expected_head_oid": "a" * 40, "method": "squash"},
        )
        merged = client.post(
            "/api/worktrees/worktree_demo/pull-request/merge",
            json={
                "expected_head_oid": "a" * 40,
                "method": "squash",
                "delete_branch": True,
                "confirmed": True,
            },
        )
        branch_unconfirmed = client.post(
            "/api/worktrees/worktree_demo/pull-request/update-branch",
            json={"expected_head_oid": "a" * 40, "method": "merge"},
        )
        branch_updated = client.post(
            "/api/worktrees/worktree_demo/pull-request/update-branch",
            json={
                "expected_head_oid": "a" * 40, "method": "rebase",
                "remote": "upstream", "head_remote": "origin", "confirmed": True,
            },
        )
        collaboration_unconfirmed = client.patch(
            "/api/worktrees/worktree_demo/pull-request/collaboration",
            json={"expected_head_oid": "a" * 40, "add_reviewers": ["alice"]},
        )
        collaboration = client.patch(
            "/api/worktrees/worktree_demo/pull-request/collaboration",
            json={
                "expected_head_oid": "a" * 40,
                "add_reviewers": ["alice"], "remove_labels": ["waiting"],
                "milestone": "v1", "confirmed": True,
            },
        )
        queue_unconfirmed = client.post(
            "/api/worktrees/worktree_demo/pull-request/queue",
            json={"expected_head_oid": "a" * 40},
        )
        queued = client.post(
            "/api/worktrees/worktree_demo/pull-request/queue",
            json={
                "expected_head_oid": "a" * 40, "remote": "upstream",
                "head_remote": "origin", "priority": "front", "confirmed": True,
            },
        )
        dequeue_unconfirmed = client.request(
            "DELETE", "/api/worktrees/worktree_demo/pull-request/queue",
            json={"expected_head_oid": "a" * 40},
        )
        dequeued = client.request(
            "DELETE", "/api/worktrees/worktree_demo/pull-request/queue",
            json={
                "expected_head_oid": "a" * 40, "remote": "upstream",
                "head_remote": "origin", "confirmed": True,
            },
        )
        batch_id = "worktree_" + "1" * 32
        batch_status = client.post(
            "/api/pull-requests/managed/batch/status",
            json={"items": [{"worktree_id": batch_id}]},
        )
        batch_unconfirmed = client.patch(
            "/api/pull-requests/managed/batch/collaboration",
            json={"items": [{
                "worktree_id": batch_id, "expected_head_oid": "a" * 40,
                "add_reviewers": ["alice"],
            }]},
        )
        batch_collaboration = client.patch(
            "/api/pull-requests/managed/batch/collaboration",
            json={"items": [{
                "worktree_id": batch_id, "expected_head_oid": "a" * 40,
                "add_reviewers": ["alice"],
            }], "confirmed": True},
        )
        thread_unconfirmed = client.patch(
            "/api/worktrees/worktree_demo/pull-request/review-thread",
            json={
                "expected_head_oid": "a" * 40, "thread_id": "PRRT_thread123",
                "resolved": True,
            },
        )
        thread_updated = client.patch(
            "/api/worktrees/worktree_demo/pull-request/review-thread",
            json={
                "expected_head_oid": "a" * 40, "thread_id": "PRRT_thread123",
                "resolved": True, "confirmed": True,
            },
        )
        file_updated = client.patch(
            "/api/worktrees/worktree_demo/pull-request/file-viewed",
            json={
                "expected_head_oid": "a" * 40, "path": "src/demo.py",
                "viewed": True, "confirmed": True,
            },
        )
        merge_group_unconfirmed = client.post(
            "/api/worktrees/worktree_demo/pull-request/merge-group/retry-failed",
            json={
                "expected_head_oid": "a" * 40,
                "expected_merge_group_oid": "b" * 40,
                "workflow_run_id": 701, "expected_run_attempt": 2,
            },
        )
        merge_group_retried = client.post(
            "/api/worktrees/worktree_demo/pull-request/merge-group/retry-failed",
            json={
                "expected_head_oid": "a" * 40,
                "expected_merge_group_oid": "b" * 40,
                "workflow_run_id": 701, "expected_run_attempt": 2,
                "remote": "upstream", "head_remote": "origin", "confirmed": True,
            },
        )
        stack_plan = client.post(
            "/api/pull-requests/managed/stack/plan",
            json={"items": [{"worktree_id": batch_id}]},
        )
        stack_unconfirmed = client.post(
            "/api/pull-requests/managed/stack/refresh",
            json={"items": [{
                "worktree_id": batch_id, "expected_head_oid": "a" * 40,
            }]},
        )
        stack_refreshed = client.post(
            "/api/pull-requests/managed/stack/refresh",
            json={"items": [{
                "worktree_id": batch_id, "expected_head_oid": "a" * 40,
            }], "method": "rebase", "confirmed": True},
        )

    assert viewed.status_code == 200
    assert viewed.json()["review_decision"] == "APPROVED"
    assert updated.json() == {"number": 42, "changed": True}
    assert unconfirmed.status_code == 422
    assert merged.json()["state"] == "MERGED"
    merge_call = next(item for item in calls if item[0] == "merge")
    assert merge_call[2]["expected_head_oid"] == "a" * 40
    assert merge_call[2]["delete_branch"] is True
    assert branch_unconfirmed.status_code == 422
    assert branch_updated.json()["head_oid"] == "b" * 40
    branch_call = next(item for item in calls if item[0] == "branch")
    assert branch_call[2]["method"] == "rebase"
    assert branch_call[2]["head_remote"] == "origin"
    assert collaboration_unconfirmed.status_code == 422
    assert collaboration.json()["changed"] is True
    collaboration_call = next(item for item in calls if item[0] == "collaboration")
    assert collaboration_call[2]["add_reviewers"] == ["alice"]
    assert collaboration_call[2]["remove_labels"] == ["waiting"]
    assert queue_unconfirmed.status_code == 422
    assert queued.json()["queue_requested"] is True
    queue_call = next(item for item in calls if item[0] == "queue")
    assert queue_call[2]["remote"] == "upstream"
    assert queue_call[2]["head_remote"] == "origin"
    assert queue_call[2]["priority"] == "front"
    assert dequeue_unconfirmed.status_code == 422
    assert dequeued.json()["queue_removed"] is True
    dequeue_call = next(item for item in calls if item[0] == "dequeue")
    assert dequeue_call[2]["remote"] == "upstream"
    assert dequeue_call[2]["head_remote"] == "origin"
    assert batch_status.status_code == 200
    assert batch_unconfirmed.status_code == 422
    assert batch_collaboration.json()["succeeded"] == 1
    assert thread_unconfirmed.status_code == 422
    assert thread_updated.json()["resolved"] is True
    assert file_updated.json()["viewed"] is True
    assert merge_group_unconfirmed.status_code == 422
    assert merge_group_retried.json()["accepted"] is True
    merge_group_call = next(item for item in calls if item[0] == "merge-group-retry")
    assert merge_group_call[2]["expected_merge_group_oid"] == "b" * 40
    assert merge_group_call[2]["expected_run_attempt"] == 2
    assert stack_plan.json()["stack"]["number"] == 7
    assert stack_unconfirmed.status_code == 422
    assert stack_refreshed.json()["failed"] == 0
    assert next(item for item in calls if item[0] == "stack-refresh")[2] == "rebase"
    batch_call = next(item for item in calls if item[0] == "batch-collaboration")
    assert batch_call[1][0]["expected_head_oid"] == "a" * 40


def test_pinned_sessions_sort_before_newer_unpinned_sessions(tmp_path):
    with make_client(tmp_path) as client:
        client.post("/api/chat", json={"message": "First", "thread_id": "first-thread"})
        client.post("/api/chat", json={"message": "Second", "thread_id": "second-thread"})
        client.patch("/api/sessions/first-thread", json={"pinned": True})

        history = client.get("/api/history")

    assert [item["thread_id"] for item in history.json()["items"][:2]] == [
        "first-thread",
        "second-thread",
    ]


def test_session_metadata_rejects_invalid_or_busy_archive_requests(tmp_path):
    with make_client(tmp_path) as client:
        sessions = client.app.state.container.runtime.context_engine.sessions
        sessions.save("busy-thread", [], {})
        client.app.state.message_queue.begin_run("busy-thread")

        invalid = client.patch("/api/sessions/busy-thread", json={"title": "   "})
        busy = client.patch("/api/sessions/busy-thread", json={"archived": True})
        missing = client.patch("/api/sessions/missing-thread", json={"pinned": True})

    assert invalid.status_code == 422
    assert busy.status_code == 409
    assert missing.status_code == 404


def test_session_archive_losing_run_claim_race_does_not_mutate_state(
    monkeypatch,
    tmp_path,
):
    with make_client(tmp_path) as client:
        sessions = client.app.state.container.runtime.context_engine.sessions
        queue = client.app.state.message_queue
        sessions.save("archive-race", [], {})
        original_mutate = queue.mutate_if_idle

        def run_claim_wins(thread_id, mutation):
            queue.begin_run(thread_id)
            return original_mutate(thread_id, mutation)

        monkeypatch.setattr(queue, "mutate_if_idle", run_claim_wins)
        response = client.patch(
            "/api/sessions/archive-race",
            json={"archived": True},
        )
        saved = sessions.load("archive-race")

    assert response.status_code == 409
    assert saved["metadata"]["archived"] is False


def test_session_fork_is_visible_immediately_and_keeps_parent_provenance(tmp_path):
    with make_client(tmp_path) as client:
        client.post(
            "/api/chat",
            json={"message": "Original task", "thread_id": "source-thread"},
        )
        source_goal = client.post(
            "/api/threads/source-thread/goal",
            json={"objective": "Original long-running goal"},
        ).json()

        forked = client.post(
            "/api/sessions/source-thread/fork",
            json={"thread_id": "fork-thread", "title": "Alternative task"},
        )
        history = client.get("/api/history")

    assert forked.status_code == 201
    assert forked.json()["thread_id"] == "fork-thread"
    assert forked.json()["metadata"]["parent_thread_id"] == "source-thread"
    assert forked.json()["metadata"]["title"] == "Alternative task"
    assert forked.json()["goal"]["objective"] == "Original long-running goal"
    assert forked.json()["goal"]["goal_id"] != source_goal["goal_id"]
    assert {item["thread_id"] for item in history.json()["items"]} == {
        "source-thread",
        "fork-thread",
    }


def test_session_fork_rejects_busy_missing_and_colliding_requests(tmp_path):
    with make_client(tmp_path) as client:
        sessions = client.app.state.container.runtime.context_engine.sessions
        sessions.save("source-thread", [], {})
        sessions.save("existing-thread", [], {})
        client.app.state.message_queue.begin_run("source-thread")

        busy = client.post(
            "/api/sessions/source-thread/fork",
            json={"thread_id": "busy-fork"},
        )
        client.app.state.message_queue.finish_run("source-thread")
        collision = client.post(
            "/api/sessions/source-thread/fork",
            json={"thread_id": "existing-thread"},
        )
        missing = client.post(
            "/api/sessions/missing-thread/fork",
            json={"thread_id": "missing-fork"},
        )

    assert busy.status_code == 409
    assert collision.status_code == 409
    assert missing.status_code == 404


def test_session_fork_rejects_recoverable_checkpoint_without_partial_copy(tmp_path):
    with make_client(tmp_path) as client:
        sessions = client.app.state.container.runtime.context_engine.sessions
        sessions.save("recoverable-fork-source", [], {})
        checkpoints = client.app.state.container.runtime.checkpoints

        async def mark_recoverable():
            await checkpoints.record_run(
                checkpoint_thread_id="recoverable-fork-source:open-run",
                conversation_thread_id="recoverable-fork-source",
                run_id="recoverable-fork-run",
                status="recoverable",
            )

        client.portal.call(mark_recoverable)
        blocked = client.post(
            "/api/sessions/recoverable-fork-source/fork",
            json={"thread_id": "must-not-exist"},
        )
        destination = client.get("/api/sessions/must-not-exist")

    assert blocked.status_code == 409
    assert "Recoverable" in blocked.json()["detail"]
    assert destination.json()["updated_at"] is None


def test_session_fork_reserves_destination_identity(tmp_path):
    with make_client(tmp_path) as client:
        sessions = client.app.state.container.runtime.context_engine.sessions
        sessions.save("fork-source", [], {})
        client.app.state.message_queue.begin_run("reserved-destination")

        blocked = client.post(
            "/api/sessions/fork-source/fork",
            json={"thread_id": "reserved-destination"},
        )
        source_released = not client.app.state.message_queue.is_active("fork-source")

    assert blocked.status_code == 409
    assert source_released is True


def test_session_fork_queues_messages_arriving_after_snapshot_boundary(
    monkeypatch,
    tmp_path,
):
    delivered: list[dict] = []
    with make_client(tmp_path) as client:
        container = client.app.state.container
        sessions = container.runtime.context_engine.sessions
        sessions.save(
            "fork-boundary-source",
            [{"id": "before", "role": "user", "content": "before fork"}],
            {},
        )
        original_fork = sessions.fork

        def fork_while_message_arrives(*args, **kwargs):
            assert client.app.state.message_queue.is_active("fork-boundary-source")
            client.app.state.message_queue.enqueue(
                "fork-boundary-source",
                {"message": "after boundary", "attachments": []},
            )
            return original_fork(*args, **kwargs)

        async def record_queued_message(**kwargs):
            delivered.append(kwargs)

        monkeypatch.setattr(sessions, "fork", fork_while_message_arrives)
        container.set_queued_message_handler(record_queued_message)

        forked = client.post(
            "/api/sessions/fork-boundary-source/fork",
            json={"thread_id": "fork-boundary-destination"},
        )

    assert forked.status_code == 201
    assert [item["content"] for item in forked.json()["messages"]] == ["before fork"]
    assert delivered[0]["thread_id"] == "fork-boundary-source"
    assert delivered[0]["message"] == "after boundary"
    assert client.app.state.message_queue.size("fork-boundary-source") == 0


def test_session_handoff_requires_binding_then_imports_once_in_plan_mode(tmp_path):
    source_project = tmp_path / "source-project"
    target_project = tmp_path / "target-project"
    for project in (source_project, target_project):
        project.mkdir()
        subprocess.run(["git", "init", str(project)], check=True, capture_output=True)
        subprocess.run(
            ["git", "-C", str(project), "remote", "add", "origin", "https://example.com/team/demo.git"],
            check=True,
            capture_output=True,
        )

    def project_client(project, data_name):
        settings = Settings(
            _env_file=None,
            llm_provider="local",
            memory_backend="local",
            agent_workspace=project,
            bigbox_memory_dir=tmp_path / data_name,
            checkpoint_enabled=False,
            goal_continuation_enabled=False,
        )
        capabilities = CapabilityManager(
            tmp_path / f"{data_name}-capabilities.json",
            runtime_workspace=project,
            skill_roots=[],
            plugin_roots=[],
            managed_plugin_root=tmp_path / f"{data_name}-plugins",
        )
        return TestClient(create_app(settings, capability_manager=capabilities))

    with project_client(source_project, "source-data") as source:
        source_ref = next(
            item for item in source.get("/api/projects").json()["items"] if item["current"]
        )
        sessions = source.app.state.container.runtime.context_engine.sessions
        sessions.save(
            "portable-task",
            [
                {"id": "u1", "role": "user", "content": "检查这个项目"},
                {"id": "a1", "role": "assistant", "content": "检查完成"},
            ],
            {
                "project_context": {
                    "project_name": source_project.name,
                    "project_path": str(source_project),
                    "project_id": source_ref["project_id"],
                    "project_host_id": source_ref["project_host_id"],
                    "portable_key": source_ref["portable_key"],
                    "relative_path": ".",
                    "selected_files": [],
                },
                "execution_trace": [{"path": str(source_project / "secret")}],
            },
        )
        sessions.set_collaboration_mode("portable-task", "build")
        exported = source.get("/api/sessions/portable-task/handoff")

    assert exported.status_code == 200
    bundle = exported.json()["bundle"]
    assert str(source_project) not in str(bundle)
    assert "execution_trace" not in str(bundle)

    with project_client(target_project, "target-data") as target:
        missing_binding = target.post(
            "/api/session-handoffs/import",
            json={"bundle": bundle, "confirmed": True},
        )
        target_ref = next(
            item for item in target.get("/api/projects").json()["items"] if item["current"]
        )
        binding = target.post(
            "/api/projects/bindings",
            json={
                "source_host_id": bundle["source_host_id"],
                "source_project_id": bundle["project"]["project_id"],
                "portable_key": bundle["project"]["portable_key"],
                "local_project_id": target_ref["project_id"],
                "confirmed": True,
            },
        )
        tampered_bundle = json.loads(json.dumps(bundle))
        tampered_bundle["session"]["messages"][0]["content"] = "tampered"
        tampered = target.post(
            "/api/session-handoffs/import",
            json={"bundle": tampered_bundle, "confirmed": True},
        )
        empty_after_tamper = target.get("/api/history").json()["items"]
        first = target.post(
            "/api/session-handoffs/import",
            json={"bundle": bundle, "confirmed": True},
        )
        retry = target.post(
            "/api/session-handoffs/import",
            json={"bundle": bundle, "confirmed": True},
        )
        history = target.get("/api/history").json()["items"]

    assert missing_binding.status_code == 409
    assert binding.status_code == 201
    assert tampered.status_code == 422
    assert empty_after_tamper == []
    assert first.status_code == 200
    assert first.json()["created"] is True
    assert retry.status_code == 200
    assert retry.json()["created"] is False
    assert retry.json()["task"]["thread_id"] == first.json()["task"]["thread_id"]
    assert first.json()["task"]["metadata"]["collaboration_mode"] == "plan"
    assert first.json()["task"]["metadata"]["handoff_source_mode"] == "build"
    assert first.json()["task"]["state"]["project_context"]["project_path"] == str(
        target_project.resolve()
    )
    assert len(history) == 1


def test_session_handoff_rejects_unconfirmed_active_and_recoverable_exports(tmp_path):
    with make_client(tmp_path) as client:
        sessions = client.app.state.container.runtime.context_engine.sessions
        sessions.save("busy-handoff", [], {})
        sessions.save("recoverable-handoff", [], {})
        unconfirmed = client.post(
            "/api/session-handoffs/import",
            json={"bundle": {}, "confirmed": False},
        )
        client.app.state.message_queue.begin_run("busy-handoff")
        busy = client.get("/api/sessions/busy-handoff/handoff")
        client.app.state.message_queue.finish_run("busy-handoff")

        async def mark_recoverable():
            await client.app.state.container.runtime.checkpoints.record_run(
                checkpoint_thread_id="recoverable-handoff:run",
                conversation_thread_id="recoverable-handoff",
                run_id="recoverable-handoff-run",
                status="recoverable",
            )

        client.portal.call(mark_recoverable)
        recoverable = client.get("/api/sessions/recoverable-handoff/handoff")

    assert unconfirmed.status_code == 409
    assert "confirmation" in unconfirmed.json()["detail"]
    assert busy.status_code == 409
    assert recoverable.status_code == 409
    assert "Recoverable" in recoverable.json()["detail"]


def test_goal_handoff_pauses_source_and_imports_paused_on_bound_target(tmp_path):
    source_project = tmp_path / "goal-source"
    target_project = tmp_path / "goal-target"
    for project in (source_project, target_project):
        project.mkdir()
        subprocess.run(["git", "init", str(project)], check=True, capture_output=True)
        subprocess.run(
            ["git", "-C", str(project), "remote", "add", "origin", "https://example.com/team/goal-demo.git"],
            check=True,
            capture_output=True,
        )

    def project_client(project, data_name):
        settings = Settings(
            _env_file=None,
            llm_provider="local",
            memory_backend="local",
            agent_workspace=project,
            bigbox_memory_dir=tmp_path / data_name,
            checkpoint_enabled=True,
            goal_continuation_enabled=False,
        )
        capabilities = CapabilityManager(
            tmp_path / f"{data_name}-capabilities.json",
            runtime_workspace=project,
            skill_roots=[],
            plugin_roots=[],
            managed_plugin_root=tmp_path / f"{data_name}-plugins",
        )
        return TestClient(create_app(settings, capability_manager=capabilities))

    with project_client(source_project, "goal-source-data") as source:
        source_ref = next(
            item for item in source.get("/api/projects").json()["items"] if item["current"]
        )
        runtime = source.app.state.container.runtime
        runtime.context_engine.sessions.save(
            "goal-portable-task",
            [{"id": "u1", "role": "user", "content": "继续长期目标"}],
            {
                "project_context": {
                    "project_name": source_project.name,
                    "project_path": str(source_project),
                    "project_id": source_ref["project_id"],
                    "project_host_id": source_ref["project_host_id"],
                    "portable_key": source_ref["portable_key"],
                    "relative_path": ".",
                    "selected_files": [],
                }
            },
        )
        source_goal = runtime.goal_store.create(
            "goal-portable-task",
            "完成跨主机目标",
            success_criteria=["测试通过", "目标机可继续"],
            constraints=["不得迁移 checkpoint"],
        )

        async def mark_recoverable():
            await runtime.checkpoints.record_run(
                checkpoint_thread_id="goal-portable-task:source-run",
                conversation_thread_id="goal-portable-task",
                run_id="source-recoverable-run",
                status="recoverable",
                last_node="work_agent",
            )

        source.portal.call(mark_recoverable)
        prepared = source.post(
            "/api/threads/goal-portable-task/goal/handoff",
            json={"confirmed": True},
        )
        prepared_again = source.post(
            "/api/threads/goal-portable-task/goal/handoff",
            json={"confirmed": True},
        )
        paused_source = source.get("/api/threads/goal-portable-task/goal").json()

    assert prepared.status_code == 200
    bundle = prepared.json()["bundle"]
    assert prepared_again.json()["bundle"] == bundle
    assert paused_source["status"] == "paused"
    assert paused_source["continuation_run_id"] is None
    assert paused_source["revision"] == source_goal["revision"] + 1
    assert bundle["execution_boundary"] == {
        "kind": "semantic_restart",
        "source_checkpoint_status": "recoverable",
        "last_node": "work_agent",
    }
    assert "source-recoverable-run" not in str(bundle)
    assert "checkpoint_thread_id" not in str(bundle)
    assert str(source_project) not in str(bundle)

    with project_client(target_project, "goal-target-data") as target:
        missing_binding = target.post(
            "/api/goal-handoffs/import",
            json={"bundle": bundle, "confirmed": True},
        )
        target_ref = next(
            item for item in target.get("/api/projects").json()["items"] if item["current"]
        )
        binding = target.post(
            "/api/projects/bindings",
            json={
                "source_host_id": bundle["session_bundle"]["source_host_id"],
                "source_project_id": bundle["session_bundle"]["project"]["project_id"],
                "portable_key": bundle["session_bundle"]["project"]["portable_key"],
                "local_project_id": target_ref["project_id"],
                "confirmed": True,
            },
        )
        tampered_bundle = json.loads(json.dumps(bundle))
        tampered_bundle["goal"]["objective"] = "tampered"
        tampered = target.post(
            "/api/goal-handoffs/import",
            json={"bundle": tampered_bundle, "confirmed": True},
        )
        imported_session = target.post(
            "/api/session-handoffs/import",
            json={"bundle": bundle["session_bundle"], "confirmed": True},
        )
        target_thread = imported_session.json()["task"]["thread_id"]
        existing_goal = target.post(
            f"/api/threads/{target_thread}/goal",
            json={"objective": "目标机原有目标"},
        )
        conflict = target.post(
            "/api/goal-handoffs/import",
            json={"bundle": bundle, "confirmed": True},
        )
        conflicted_session = target.get(f"/api/sessions/{target_thread}").json()
        discard_without_confirmation = target.delete(
            f"/api/sessions/{target_thread}/goal-handoff"
        )
        discarded = target.delete(
            f"/api/sessions/{target_thread}/goal-handoff?confirm=true"
        )
        discarded_session = target.get(f"/api/sessions/{target_thread}").json()
        cleared = target.patch(
            f"/api/threads/{target_thread}/goal",
            json={"action": "clear"},
        )
        imported = target.post(
            "/api/goal-handoffs/import",
            json={"bundle": bundle, "confirmed": True},
        )
        retried = target.post(
            "/api/goal-handoffs/import",
            json={"bundle": bundle, "confirmed": True},
        )
        restored = target.get(f"/api/sessions/{target_thread}").json()
        resumed = target.patch(
            f"/api/threads/{target_thread}/goal",
            json={"action": "resume"},
        )

    assert missing_binding.status_code == 409
    assert binding.status_code == 201
    assert tampered.status_code == 422
    assert imported_session.status_code == 200
    assert existing_goal.status_code == 201
    assert conflict.status_code == 409
    assert conflicted_session["metadata"]["goal_handoff_status"] == "conflict"
    assert discard_without_confirmation.status_code == 409
    assert discarded.status_code == 200
    assert discarded.json()["status"] == "discarded"
    assert "goal_handoff_pending" not in discarded_session["state"]
    assert cleared.status_code == 200
    assert cleared.json()["status"] == "cleared"
    assert imported.status_code == 200
    assert imported.json()["session_created"] is False
    assert imported.json()["goal_created"] is True
    assert imported.json()["task"]["metadata"]["collaboration_mode"] == "plan"
    assert imported.json()["goal"]["status"] == "paused"
    assert imported.json()["goal"]["handoff_source_status"] == "active"
    assert retried.json()["session_created"] is False
    assert retried.json()["goal_created"] is False
    assert retried.json()["task"]["updated_at"] == imported.json()["task"]["updated_at"]
    assert restored["metadata"]["goal_handoff_status"] == "complete"
    assert "goal_handoff_pending" not in restored["state"]
    assert restored["state"]["project_context"]["project_path"] == str(
        target_project.resolve()
    )
    assert resumed.status_code == 200
    assert resumed.json()["status"] == "active"


def test_goal_handoff_requires_confirmation_and_idle_unfinished_goal(tmp_path):
    with make_client(tmp_path) as client:
        sessions = client.app.state.container.runtime.context_engine.sessions
        goals = client.app.state.container.runtime.goal_store
        sessions.save("handoff-no-goal", [], {})
        sessions.save("handoff-busy-goal", [], {})
        created = goals.create("handoff-busy-goal", "保持未暂停")

        unconfirmed = client.post(
            "/api/threads/handoff-busy-goal/goal/handoff",
            json={"confirmed": False},
        )
        client.app.state.message_queue.begin_run("handoff-busy-goal")
        busy = client.post(
            "/api/threads/handoff-busy-goal/goal/handoff",
            json={"confirmed": True},
        )
        client.app.state.message_queue.finish_run("handoff-busy-goal")
        missing = client.post(
            "/api/threads/handoff-no-goal/goal/handoff",
            json={"confirmed": True},
        )
        unchanged = goals.unfinished("handoff-busy-goal")

    assert unconfirmed.status_code == 409
    assert busy.status_code == 409
    assert missing.status_code == 404
    assert unchanged["status"] == "active"
    assert unchanged["revision"] == created["revision"]


def test_permanent_delete_requires_archived_idle_session_and_does_not_resurface(tmp_path):
    with make_client(tmp_path) as client:
        client.post(
            "/api/chat",
            json={"message": "Delete me", "thread_id": "delete-thread"},
        )
        client.post(
            "/api/threads/delete-thread/goal",
            json={"objective": "Sensitive delete goal", "constraints": ["secret"]},
        )
        subagents = client.app.state.container.runtime.subagent_store
        child = subagents.create(
            logical_id="delete-child",
            thread_id="delete-thread",
            parent_run_id="delete-run",
            agent="work_agent",
            task_type="work",
            request="Sensitive child request",
            authority={"secret": "value"},
        )
        subagents.add_message(
            child["subagent_id"],
            direction="parent_to_child",
            kind="request",
            payload={"text": "Sensitive child message"},
        )
        not_archived = client.delete("/api/sessions/delete-thread")
        client.patch("/api/sessions/delete-thread", json={"archived": True})
        client.app.state.message_queue.begin_run("delete-thread")
        busy = client.delete("/api/sessions/delete-thread")
        client.app.state.message_queue.finish_run("delete-thread")

        deleted = client.delete("/api/sessions/delete-thread")
        history = client.get("/api/history?include_archived=true")
        tombstone = client.get("/api/sessions/delete-thread")
        erased_goal = client.get("/api/threads/delete-thread/goal")
        erased_child = subagents.get(child["subagent_id"])
        erased_child_messages = subagents.messages(child["subagent_id"])

    assert not_archived.status_code == 409
    assert busy.status_code == 409
    assert deleted.status_code == 204
    assert history.json()["items"] == []
    assert tombstone.status_code == 410
    assert erased_goal.json()["objective"] == "[deleted]"
    assert erased_goal.json()["constraints"] == []
    assert erased_child["request"] == "[deleted]"
    assert erased_child["authority"] == {}
    assert erased_child_messages[0]["payload"] == {}


def test_permanent_delete_requires_linked_automation_to_be_removed(tmp_path):
    with make_client(tmp_path) as client:
        client.post(
            "/api/chat",
            json={"message": "Automation owner", "thread_id": "linked-thread"},
        )
        client.patch("/api/sessions/linked-thread", json={"archived": True})
        automation = client.post(
            "/api/automations",
            json={
                "name": "Linked schedule",
                "prompt": "Do linked work",
                "thread_id": "linked-thread",
                "schedule": {"kind": "daily", "time": "09:00"},
                "timezone": "UTC",
            },
        ).json()

        blocked = client.delete("/api/sessions/linked-thread")
        client.delete(f"/api/automations/{automation['automation_id']}")
        deleted = client.delete("/api/sessions/linked-thread")

    assert blocked.status_code == 409
    assert "automations" in blocked.json()["detail"]
    assert deleted.status_code == 204


def test_permanent_delete_rejects_recoverable_checkpoint_then_erases_it(tmp_path):
    with make_client(tmp_path) as client:
        client.post(
            "/api/chat",
            json={"message": "Recover me", "thread_id": "recover-delete"},
        )
        client.patch("/api/sessions/recover-delete", json={"archived": True})
        checkpoints = client.app.state.container.runtime.checkpoints

        async def mark_recoverable():
            await checkpoints.record_run(
                checkpoint_thread_id="recover-delete:open-run",
                conversation_thread_id="recover-delete",
                run_id="recover-delete-open-run",
                status="recoverable",
            )

        client.portal.call(mark_recoverable)
        blocked = client.delete("/api/sessions/recover-delete")
        client.portal.call(checkpoints.erase_conversation, "recover-delete")
        deleted = client.delete("/api/sessions/recover-delete")

    assert blocked.status_code == 409
    assert "Recoverable" in blocked.json()["detail"]
    assert deleted.status_code == 204


def test_permanent_delete_holds_and_releases_runtime_request_lease(
    monkeypatch,
    tmp_path,
):
    observed_request_leases: list[int] = []
    with make_client(tmp_path) as client:
        client.post(
            "/api/chat",
            json={"message": "Lease protected delete", "thread_id": "lease-delete"},
        )
        client.patch("/api/sessions/lease-delete", json={"archived": True})
        container = client.app.state.container
        checkpoints = container.runtime.checkpoints
        original_erase = checkpoints.erase_conversation

        async def observe_erase(thread_id):
            observed_request_leases.append(
                container.diagnostics()["active_request_leases"]
            )
            await original_erase(thread_id)

        monkeypatch.setattr(checkpoints, "erase_conversation", observe_erase)
        deleted = client.delete("/api/sessions/lease-delete")
        after = container.diagnostics()["active_request_leases"]

    assert deleted.status_code == 204
    assert observed_request_leases == [1]
    assert after == 0


def test_permanent_delete_requires_task_worktree_removal(monkeypatch, tmp_path):
    with make_client(tmp_path) as client:
        client.post(
            "/api/chat",
            json={"message": "Worktree owner", "thread_id": "worktree-delete"},
        )
        client.patch("/api/sessions/worktree-delete", json={"archived": True})
        manager = client.app.state.container.worktree_manager
        monkeypatch.setattr(
            manager,
            "list",
            lambda **_kwargs: [
                {"owner_type": "task", "owner_id": "worktree-delete", "status": "active"}
            ],
        )
        blocked = client.delete("/api/sessions/worktree-delete")
        monkeypatch.setattr(
            manager,
            "list",
            lambda **_kwargs: [
                {"owner_type": "task", "owner_id": "worktree-delete", "status": "removed"}
            ],
        )
        deleted = client.delete("/api/sessions/worktree-delete")

    assert blocked.status_code == 409
    assert "worktrees" in blocked.json()["detail"]
    assert deleted.status_code == 204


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
    assert pending.json()["persistence"] == "durable_reapproval"
    assert pending.json()["recoverable"] == []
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


def test_interrupted_approval_resume_reuses_run_but_not_old_decision(
    tmp_path,
    monkeypatch,
):
    with make_client(tmp_path) as client:
        runtime = client.app.state.container.runtime
        runtime.context_engine.sessions.save(
            "resume-thread",
            [{"id": "user-1", "role": "user", "content": "继续修改文件"}],
            {"project_context": {}},
        )
        now = time.time()
        request = ApprovalRequest(
            approval_id="old-approval",
            run_id="resume-run",
            thread_id="resume-thread",
            tool_call_id="old-tool-call-hash",
            tool_name="write_workspace_file",
            risk_level="write",
            summary="修改文件需要批准",
            arguments_preview={"path": "private.txt"},
            created_at=now,
            expires_at=now + 30,
        )
        runtime.approval_store.record_pending(request)
        runtime.approval_store.interrupt_pending("resume-run")

        async def recoverable(_run_id):
            return {"run_id": "resume-run", "status": "recoverable"}

        calls = []

        async def resumed(_self, *args, **kwargs):
            calls.append((args, kwargs))
            return {
                "manager_result": {},
                "task_type": "coding",
                "selected_agent": "work_agent",
                "route_reason": "resume",
                "final_result": {"content": "done"},
            }

        monkeypatch.setattr(runtime.checkpoints, "get_status_by_run_id", recoverable)
        monkeypatch.setattr(AgentGraph, "ainvoke", resumed)
        response = client.post(
            "/api/runs/resume-run/approvals/old-approval/resume"
        )
        old = runtime.approval_store.get("old-approval")

    assert response.status_code == 200
    assert "RUN_FINISHED" in response.text
    assert len(calls) == 1
    assert calls[0][1]["run_id"] == "resume-run"
    assert calls[0][1]["thread_id"] == "resume-thread"
    assert old.status == "resume_requested"
    assert old.status != "approved"


def test_permission_template_crud_and_apply_copies_policy(tmp_path):
    with make_client(tmp_path) as client:
        created = client.post(
            "/api/permission-templates",
            json={"name": "禁止私密目录", "denied_paths": ["private/**"]},
        )
        template_id = created.json()["template_id"]
        listed = client.get("/api/permission-templates")
        applied = client.post(
            f"/api/sessions/template-thread/permission-templates/{template_id}/apply"
        )
        deleted = client.delete(f"/api/permission-templates/{template_id}")
        session = client.get("/api/sessions/template-thread")

    assert created.status_code == 200
    assert listed.json()["count"] == 1
    assert applied.status_code == 200
    assert applied.json()["session"]["metadata"]["task_permissions"][
        "denied_paths"
    ] == ["private/**"]
    assert deleted.json() == {"deleted": True}
    assert session.json()["metadata"]["task_permissions"]["denied_paths"] == [
        "private/**"
    ]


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


def test_opaque_project_id_resolves_tree_chat_and_reviewed_guidance_write(tmp_path):
    project = tmp_path / "opaque-project"
    project.mkdir()
    (project / "pyproject.toml").write_text("[project]\nname='opaque'\n", encoding="utf-8")
    settings = Settings(
        _env_file=None, llm_provider="local", memory_backend="local",
        agent_workspace=project, bigbox_memory_dir=tmp_path / "data",
        goal_continuation_enabled=False,
    )
    capabilities = CapabilityManager(
        tmp_path / "capabilities.json", skill_roots=[], runtime_workspace=project,
        plugin_roots=[], managed_plugin_root=tmp_path / "plugins",
    )
    with TestClient(
        create_app(settings, env_path=tmp_path / ".env", capability_manager=capabilities)
    ) as client:
        item = next(
            value for value in client.get("/api/projects").json()["items"]
            if value["current"]
        )
        tree = client.get(
            "/api/projects/tree", params={"project_id": item["project_id"]}
        )
        chat = client.post(
            "/api/chat",
            json={"thread_id": "opaque-project-thread", "message": "检查项目",
                  "project_context": {"project_id": item["project_id"]}},
        )
        session = client.get("/api/sessions/opaque-project-thread")
        file_state = client.get(
            "/api/projects/guidance/file",
            params={"project_id": item["project_id"], "filename": "AGENTS.md"},
        )
        guidance = {
            "project_id": item["project_id"], "relative_path": ".",
            "filename": "AGENTS.md", "content": "opaque identity rule",
            "expected_sha256": None, "thread_id": "opaque-guidance-thread",
        }
        preview = client.post("/api/projects/guidance/preview", json=guidance)
        applied = client.post(
            "/api/projects/guidance/apply",
            json={**guidance, "confirmed": True,
                  "preview_token": preview.json()["preview_token"]},
        )

    assert tree.status_code == 200
    assert tree.json()["project"]["project_id"] == item["project_id"]
    assert chat.status_code == 200
    context = session.json()["state"]["project_context"]
    assert context["project_id"] == item["project_id"]
    assert context["project_path"] == str(project.resolve())
    assert file_state.status_code == 200
    assert applied.status_code == 200
    assert (project / "AGENTS.md").read_text(encoding="utf-8") == "opaque identity rule\n"


def test_cross_host_project_binding_requires_explicit_confirmed_checkout(
    tmp_path, monkeypatch
):
    project = tmp_path / "binding-project"
    project.mkdir()
    (project / ".git").mkdir()
    (project / "pyproject.toml").write_text("[project]\nname='binding'\n", encoding="utf-8")
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *_args, **_kwargs: subprocess.CompletedProcess(
            [], 0, "https://example.com/team/binding.git\n", ""
        ),
    )
    settings = Settings(
        _env_file=None, llm_provider="local", memory_backend="local",
        agent_workspace=project, bigbox_memory_dir=tmp_path / "data",
        goal_continuation_enabled=False,
    )
    capabilities = CapabilityManager(
        tmp_path / "capabilities.json", skill_roots=[], runtime_workspace=project,
        plugin_roots=[], managed_plugin_root=tmp_path / "plugins",
    )
    source_host_id = "host_" + "f" * 32
    source_project_id = "project_" + "e" * 32
    with TestClient(
        create_app(settings, env_path=tmp_path / ".env", capability_manager=capabilities)
    ) as client:
        local = next(
            item for item in client.get("/api/projects").json()["items"]
            if item["current"]
        )
        saved = client.app.state.container.runtime.context_engine.sessions.save(
            "mobile-binding-move",
            [{"role": "user", "content": "move me"}],
            {},
        )
        candidates = client.get(
            "/api/projects/binding-candidates",
            params={"portable_key": local["portable_key"]},
        )
        body = {
            "source_host_id": source_host_id,
            "source_project_id": source_project_id,
            "portable_key": local["portable_key"],
            "local_project_id": local["project_id"],
        }
        unconfirmed = client.post("/api/projects/bindings", json=body)
        before = client.get(
            "/api/projects/tree",
            params={**body, "project_id": source_project_id,
                    "project_host_id": source_host_id},
        )
        move_before_binding = client.post(
            "/api/sessions/mobile-binding-move/project-move/preview",
            json={
                "expected_updated_at": saved["updated_at"],
                "target_project_id": source_project_id,
                "target_project_host_id": source_host_id,
                "target_portable_key": local["portable_key"],
            },
        )
        bound = client.post(
            "/api/projects/bindings", json={**body, "confirmed": True}
        )
        after = client.get(
            "/api/projects/tree",
            params={"project_id": source_project_id,
                    "project_host_id": source_host_id,
                    "portable_key": local["portable_key"]},
        )
        move_after_binding = client.post(
            "/api/sessions/mobile-binding-move/project-move/preview",
            json={
                "expected_updated_at": saved["updated_at"],
                "target_project_id": source_project_id,
                "target_project_host_id": source_host_id,
                "target_portable_key": local["portable_key"],
            },
        )
        move_execute = client.post(
            "/api/sessions/mobile-binding-move/project-move",
            json={
                "expected_updated_at": saved["updated_at"],
                "target_project_id": source_project_id,
                "target_project_host_id": source_host_id,
                "target_portable_key": local["portable_key"],
                "move_id": "project_move_" + "7" * 32,
                "confirmed": True,
            },
        )
        bindings = client.get("/api/projects/bindings")
        unconfirmed_delete = client.request(
            "DELETE", "/api/projects/bindings",
            json={"source_host_id": source_host_id,
                  "source_project_id": source_project_id},
        )
        deleted = client.request(
            "DELETE", "/api/projects/bindings",
            json={"source_host_id": source_host_id,
                  "source_project_id": source_project_id, "confirmed": True},
        )
        after_delete = client.get(
            "/api/projects/tree",
            params={"project_id": source_project_id,
                    "project_host_id": source_host_id,
                    "portable_key": local["portable_key"]},
        )

    assert candidates.status_code == 200
    assert candidates.json()["items"] == [{
        "name": project.name,
        "kind": "Python",
        "current": True,
        "project_id": local["project_id"],
        "project_host_id": local["project_host_id"],
        "portable_key": local["portable_key"],
    }]
    assert "path" not in str(candidates.json())
    assert unconfirmed.status_code == 422
    assert before.status_code == 422
    assert move_before_binding.status_code == 422
    assert move_before_binding.json()["detail"]["code"] == "project_binding_required"
    assert bound.status_code == 201
    assert after.status_code == 200
    assert move_after_binding.status_code == 200
    assert move_after_binding.json()["target_project_id"] == local["project_id"]
    assert move_execute.status_code == 200
    assert move_execute.json()["task"]["state"]["project_context"]["project_id"] == (
        local["project_id"]
    )
    assert after.json()["project"]["project_id"] == local["project_id"]
    assert bindings.json()["count"] == 1
    assert all("path" not in str(item) for item in bindings.json()["items"])
    assert unconfirmed_delete.status_code == 422
    assert deleted.status_code == 200
    assert deleted.json()["event"]["action"] == "delete_project_binding"
    assert after_delete.status_code == 422


def test_project_profile_exposes_effective_rules_and_applies_default_mode(tmp_path):
    project = tmp_path / "profile-project"
    nested = project / "src"
    nested.mkdir(parents=True)
    (project / "pyproject.toml").write_text("[project]\nname='demo'\n", encoding="utf-8")
    (project / "AGENTS.md").write_text("root project rule", encoding="utf-8")
    (nested / "AGENTS.override.md").write_text("nested override", encoding="utf-8")
    original_files = {path.relative_to(project) for path in project.rglob("*")}
    settings = Settings(
        _env_file=None,
        llm_provider="local",
        memory_backend="local",
        agent_workspace=project,
        bigbox_memory_dir=tmp_path / "data",
    )
    capabilities = CapabilityManager(
        tmp_path / "capabilities.json",
        skill_roots=[],
        runtime_workspace=project,
        plugin_roots=[],
        managed_plugin_root=tmp_path / "plugins",
    )
    with TestClient(
        create_app(settings, env_path=tmp_path / ".env", capability_manager=capabilities)
    ) as client:
        assert (
            client.app.state.container.runtime.guidance_loader
            is client.app.state.container.guidance_loader
        )
        initial = client.get(
            "/api/projects/profile",
            params={"project_path": str(project), "relative_path": "src"},
        )
        configured = client.put(
            "/api/projects/profile",
            json={"project_path": str(project), "default_mode": "plan"},
        )
        refused = client.put(
            "/api/projects/profile",
            json={
                "project_path": str(tmp_path / "outside-project"),
                "default_mode": "plan",
            },
        )
        first = client.post(
            "/api/chat",
            json={
                "thread_id": "project-default-plan",
                "message": "分析项目下一步",
                "project_context": {
                    "project_path": str(project),
                    "relative_path": "src",
                },
            },
        )
        ag_ui = client.post(
            "/api/ag-ui",
            json={
                "threadId": "project-default-ag-ui",
                "runId": "project-default-ag-ui-run",
                "state": {
                    "project_context": {
                        "project_path": str(project),
                        "relative_path": "src",
                    }
                },
                "messages": [
                    {
                        "id": "project-default-ag-ui-user",
                        "role": "user",
                        "content": "分析项目规则",
                    }
                ],
                "tools": [],
                "context": [],
                "forwardedProps": {},
            },
        )
        ag_ui_events = _sse_events(ag_ui.text)
        ag_ui_session = client.get("/api/sessions/project-default-ag-ui").json()
        session = client.get("/api/sessions/project-default-plan").json()
        history = client.get("/api/history").json()["items"]
        client.put(
            "/api/sessions/project-default-plan/mode",
            json={"mode": "build"},
        )
        second = client.post(
            "/api/chat",
            json={
                "thread_id": "project-default-plan",
                "message": "继续分析",
                "project_context": {"project_path": str(project)},
            },
        )
        automation = client.post(
            "/api/automations",
            json={
                "name": "项目默认模式检查",
                "prompt": "分析项目规则",
                "thread_id": "project-default-automation",
                "schedule": {"kind": "once", "at": "2099-08-12T10:00:00+08:00"},
                "timezone": "Asia/Shanghai",
                "project_context": {"project_path": str(project)},
            },
        ).json()
        automation_run = client.post(
            f"/api/automations/{automation['automation_id']}/run"
        )
        automation_session = client.get(
            "/api/sessions/project-default-automation"
        ).json()

    project_rules = [item for item in initial.json()["rules"] if item["scope"] == "project"]
    assert initial.status_code == 200
    assert [item["content"] for item in project_rules] == [
        "root project rule",
        "nested override",
    ]
    assert all(len(item["sha256"]) == 64 for item in project_rules)
    assert configured.json()["default_mode"] == "plan"
    assert configured.json()["events"][0]["action"] == "set_default_mode"
    assert refused.status_code == 422
    assert first.json()["collaboration_mode"] == "plan"
    ag_ui_snapshot = next(
        event["snapshot"] for event in ag_ui_events if event.get("type") == "STATE_SNAPSHOT"
    )
    assert ag_ui_snapshot["collaboration_mode"] == "plan"
    assert ag_ui_session["metadata"]["collaboration_mode_source"] == "project"
    assert session["metadata"]["collaboration_mode_source"] == "project"
    history_item = next(item for item in history if item["thread_id"] == "project-default-plan")
    assert history_item["collaboration_mode"] == "plan"
    assert history_item["collaboration_mode_source"] == "project"
    assert second.json()["collaboration_mode"] == "build"
    assert automation_run.status_code == 200
    assert automation_session["metadata"]["collaboration_mode"] == "plan"
    assert automation_session["metadata"]["collaboration_mode_source"] == "project"
    assert {path.relative_to(project) for path in project.rglob("*")} == original_files


def test_project_guidance_editor_enforces_preview_mode_permissions_and_audit(tmp_path):
    project = tmp_path / "guidance-project"
    project.mkdir()
    (project / "pyproject.toml").write_text("[project]\nname='rules'\n", encoding="utf-8")
    settings = Settings(
        _env_file=None,
        llm_provider="local",
        memory_backend="local",
        agent_workspace=project,
        bigbox_memory_dir=tmp_path / "data",
        goal_continuation_enabled=False,
    )
    capabilities = CapabilityManager(
        tmp_path / "capabilities.json",
        skill_roots=[],
        runtime_workspace=project,
        plugin_roots=[],
        managed_plugin_root=tmp_path / "plugins",
    )
    base = {
        "project_path": str(project),
        "relative_path": ".",
        "filename": "AGENTS.md",
        "content": "Use exact repository evidence.",
        "expected_sha256": None,
        "thread_id": "guidance-edit",
    }
    with TestClient(
        create_app(settings, env_path=tmp_path / ".env", capability_manager=capabilities)
    ) as client:
        inspected = client.get(
            "/api/projects/guidance/file",
            params={"project_path": str(project), "relative_path": ".", "filename": "AGENTS.md"},
        )
        preview = client.post("/api/projects/guidance/preview", json=base)
        unreviewed = client.post(
            "/api/projects/guidance/apply",
            json={**base, "content": "Changed after preview", "confirmed": True,
                  "preview_token": preview.json()["preview_token"]},
        )
        applied = client.post(
            "/api/projects/guidance/apply",
            json={**base, "confirmed": True, "preview_token": preview.json()["preview_token"]},
        )
        profile = client.get(
            "/api/projects/profile",
            params={"project_path": str(project), "relative_path": "."},
        )
        revision = applied.json()["after_sha256"]

        client.put(
            "/api/projects/profile",
            json={"project_path": str(project), "default_mode": "plan"},
        )
        plan_payload = {**base, "content": "plan cannot write", "expected_sha256": revision}
        plan_preview = client.post("/api/projects/guidance/preview", json=plan_payload)
        plan_apply = client.post(
            "/api/projects/guidance/apply",
            json={**plan_payload, "confirmed": True,
                  "preview_token": plan_preview.json()["preview_token"]},
        )

        client.put("/api/sessions/guidance-readonly/mode", json={"mode": "build"})
        client.put(
            "/api/sessions/guidance-readonly/permissions",
            json={"roots": [str(project)], "denied_paths": [],
                  "read_only_paths": ["AGENTS.md"], "allowed_commands": [],
                  "denied_commands": []},
        )
        readonly_payload = {
            **plan_payload,
            "thread_id": "guidance-readonly",
            "content": "task policy cannot write",
        }
        readonly_preview = client.post("/api/projects/guidance/preview", json=readonly_payload)
        readonly_apply = client.post(
            "/api/projects/guidance/apply",
            json={**readonly_payload, "confirmed": True,
                  "preview_token": readonly_preview.json()["preview_token"]},
        )

        client.app.state.message_queue.begin_run("guidance-busy")
        busy_payload = {**plan_payload, "thread_id": "guidance-busy"}
        busy_preview = client.post("/api/projects/guidance/preview", json=busy_payload)
        busy_apply = client.post(
            "/api/projects/guidance/apply",
            json={**busy_payload, "confirmed": True,
                  "preview_token": busy_preview.json()["preview_token"]},
        )
        client.app.state.message_queue.finish_run("guidance-busy")

        async def mark_guidance_recoverable():
            await client.app.state.container.runtime.checkpoints.record_run(
                checkpoint_thread_id="guidance-recoverable:run-1",
                conversation_thread_id="guidance-recoverable",
                run_id="guidance-recoverable-run-1",
                status="recoverable",
            )

        client.portal.call(mark_guidance_recoverable)
        recoverable_payload = {**plan_payload, "thread_id": "guidance-recoverable"}
        recoverable_preview = client.post(
            "/api/projects/guidance/preview", json=recoverable_payload
        )
        recoverable_apply = client.post(
            "/api/projects/guidance/apply",
            json={**recoverable_payload, "confirmed": True,
                  "preview_token": recoverable_preview.json()["preview_token"]},
        )

    assert inspected.status_code == 200
    assert inspected.json()["exists"] is False
    assert preview.status_code == 200
    assert "+++ b/AGENTS.md" in preview.json()["diff"]
    assert unreviewed.status_code == 409
    assert applied.status_code == 200
    assert (project / "AGENTS.md").read_text(encoding="utf-8") == "Use exact repository evidence.\n"
    assert profile.json()["rules"][-1]["content"] == "Use exact repository evidence."
    assert profile.json()["guidance_events"][0]["after_sha256"] == revision
    assert "content" not in profile.json()["guidance_events"][0]
    assert plan_apply.status_code == 403
    assert readonly_apply.status_code == 403
    assert readonly_apply.json()["detail"]["code"] == "path_read_only"
    assert busy_apply.status_code == 409
    assert recoverable_apply.status_code == 409


def test_project_guidance_editor_obeys_global_read_only_policy(tmp_path):
    project = tmp_path / "globally-readonly-guidance"
    project.mkdir()
    (project / "pyproject.toml").write_text("[project]\nname='readonly'\n", encoding="utf-8")
    capabilities = CapabilityManager(
        tmp_path / "capabilities.json",
        skill_roots=[],
        runtime_workspace=project,
        plugin_roots=[],
        managed_plugin_root=tmp_path / "plugins",
    )
    capabilities.update_permissions(
        {"roots": [str(project)], "read_only_paths": ["AGENTS.md"]}
    )
    settings = Settings(
        _env_file=None,
        llm_provider="local",
        memory_backend="local",
        agent_workspace=project,
        bigbox_memory_dir=tmp_path / "data",
        goal_continuation_enabled=False,
    )
    payload = {
        "project_path": str(project),
        "relative_path": ".",
        "filename": "AGENTS.md",
        "content": "must stay read only",
        "expected_sha256": None,
        "thread_id": "global-readonly-guidance",
    }
    with TestClient(
        create_app(settings, env_path=tmp_path / ".env", capability_manager=capabilities)
    ) as client:
        preview = client.post("/api/projects/guidance/preview", json=payload)
        applied = client.post(
            "/api/projects/guidance/apply",
            json={**payload, "confirmed": True,
                  "preview_token": preview.json()["preview_token"]},
        )

    assert preview.status_code == 200
    assert applied.status_code == 403
    assert applied.json()["detail"]["scope"] == "global"
    assert applied.json()["detail"]["code"] == "path_read_only"
    assert not (project / "AGENTS.md").exists()


def test_project_guidance_history_is_bounded_metadata_and_restores_via_normal_apply(tmp_path):
    project = tmp_path / "guidance-history"
    project.mkdir()
    (project / "pyproject.toml").write_text("[project]\nname='history'\n", encoding="utf-8")
    settings = Settings(
        _env_file=None,
        llm_provider="local",
        memory_backend="local",
        agent_workspace=project,
        bigbox_memory_dir=tmp_path / "data",
        goal_continuation_enabled=False,
    )
    capabilities = CapabilityManager(
        tmp_path / "capabilities.json", skill_roots=[], runtime_workspace=project,
        plugin_roots=[], managed_plugin_root=tmp_path / "plugins",
    )
    common = {
        "project_path": str(project), "relative_path": ".", "filename": "AGENTS.md",
        "thread_id": "guidance-history-thread",
    }
    with TestClient(
        create_app(settings, env_path=tmp_path / ".env", capability_manager=capabilities)
    ) as client:
        first_payload = {**common, "content": "version one", "expected_sha256": None}
        first_preview = client.post("/api/projects/guidance/preview", json=first_payload).json()
        first = client.post(
            "/api/projects/guidance/apply",
            json={**first_payload, "confirmed": True,
                  "preview_token": first_preview["preview_token"]},
        ).json()
        second_payload = {
            **common, "content": "version two", "expected_sha256": first["after_sha256"]
        }
        second_preview = client.post("/api/projects/guidance/preview", json=second_payload).json()
        second = client.post(
            "/api/projects/guidance/apply",
            json={**second_payload, "confirmed": True,
                  "preview_token": second_preview["preview_token"]},
        ).json()
        history = client.get("/api/projects/guidance/history", params=common)
        version_one = next(
            item for item in history.json()["items"]
            if item["sha256"] == first["after_sha256"]
        )
        detail = client.get(
            f"/api/projects/guidance/history/{version_one['version_id']}", params=common
        )
        restore_payload = {
            **common,
            "content": detail.json()["content"],
            "expected_sha256": second["after_sha256"],
        }
        restore_preview = client.post(
            "/api/projects/guidance/preview", json=restore_payload
        ).json()
        restored = client.post(
            "/api/projects/guidance/apply",
            json={**restore_payload, "confirmed": True,
                  "preview_token": restore_preview["preview_token"]},
        )
        after_history = client.get("/api/projects/guidance/history", params=common)
        unconfirmed_delete = client.request(
            "DELETE",
            f"/api/projects/guidance/history/{version_one['version_id']}",
            json=common,
        )
        deleted_one = client.request(
            "DELETE",
            f"/api/projects/guidance/history/{version_one['version_id']}",
            json={**common, "confirmed": True},
        )
        cleared = client.request(
            "DELETE",
            "/api/projects/guidance/history",
            json={**common, "confirmed": True},
        )
        empty_history = client.get("/api/projects/guidance/history", params=common)

    assert history.status_code == 200
    assert len(history.json()["items"]) == 2
    assert all("content" not in item for item in history.json()["items"])
    assert detail.status_code == 200
    assert detail.json()["content"] == "version one\n"
    assert restored.status_code == 200
    assert (project / "AGENTS.md").read_text(encoding="utf-8") == "version one\n"
    assert len(after_history.json()["items"]) == 2
    assert unconfirmed_delete.status_code == 422
    assert deleted_one.status_code == 200
    assert deleted_one.json()["event"]["version_sha256"] == first["after_sha256"]
    assert cleared.status_code == 200
    assert cleared.json()["event"]["deleted_count"] == 1
    assert empty_history.json()["items"] == []
    assert len(empty_history.json()["events"]) == 2
    assert all("content" not in event for event in empty_history.json()["events"])
    assert (project / "AGENTS.md").read_text(encoding="utf-8") == "version one\n"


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


def test_mobile_withdraw_persists_metadata_and_projects_it_in_history(tmp_path):
    with make_client(tmp_path) as client:
        sessions = client.app.state.container.runtime.context_engine.sessions
        sessions.save(
            "remote-mobile",
            [
                {
                    "id": "mobile-message-1",
                    "role": "user",
                    "content": "需要撤回",
                    "quote": {
                        "message_id": "older-message",
                        "snippet": "被引用内容",
                    },
                    "queued_at": "2026-07-29T01:00:00+00:00",
                }
            ],
            {"task_type": "conversation"},
        )

        withdrawn = client.post("/api/messages/mobile-message-1/withdraw")
        missing = client.post("/api/messages/missing-message/withdraw")
        history = client.post("/api/mobile-history", json={})

    assert withdrawn.status_code == 200
    assert withdrawn.json() == {
        "status": "withdrawn",
        "message_id": "mobile-message-1",
    }
    assert missing.status_code == 404
    message = history.json()["messages"][0]
    assert message["content"] == ""
    assert message["withdrawn"] is True
    assert message["withdrawn_at"]
    assert message["quote"]["message_id"] == "older-message"
    assert message["queued_at"] == "2026-07-29T01:00:00+00:00"
    saved = sessions.load("remote-mobile")
    assert saved["state"] == {"task_type": "conversation"}
    assert saved["messages"][0]["withdrawn"] is True


def test_desktop_withdraw_targets_the_requested_thread(tmp_path):
    with make_client(tmp_path) as client:
        sessions = client.app.state.container.runtime.context_engine.sessions
        sessions.save(
            "desktop-thread",
            [{"id": "desktop-message-1", "role": "user", "content": "撤回我"}],
            {"task_type": "conversation"},
        )

        withdrawn = client.post(
            "/api/threads/desktop-thread/messages/desktop-message-1/withdraw"
        )
        missing = client.post(
            "/api/threads/desktop-thread/messages/missing-message/withdraw"
        )

    assert withdrawn.status_code == 200
    assert withdrawn.json() == {
        "status": "withdrawn",
        "message_id": "desktop-message-1",
    }
    assert missing.status_code == 404
    saved = sessions.load("desktop-thread")
    assert saved["state"] == {"task_type": "conversation"}
    assert saved["messages"][0]["withdrawn"] is True
    assert saved["messages"][0]["withdrawn_at"]


def test_withdraw_by_body_rejects_missing_and_already_withdrawn_messages(tmp_path):
    with make_client(tmp_path) as client:
        sessions = client.app.state.container.runtime.context_engine.sessions
        sessions.save(
            "body-withdraw-thread",
            [{"id": "body-message-1", "role": "user", "content": "撤回我"}],
            {"task_type": "conversation"},
        )

        withdrawn = client.post(
            "/api/withdraw",
            json={
                "session_id": "body-withdraw-thread",
                "message_id": "body-message-1",
            },
        )
        duplicate = client.post(
            "/api/withdraw",
            json={
                "session_id": "body-withdraw-thread",
                "message_id": "body-message-1",
            },
        )
        missing = client.post(
            "/api/withdraw",
            json={
                "session_id": "body-withdraw-thread",
                "message_id": "missing-message",
            },
        )

    assert withdrawn.status_code == 200
    assert withdrawn.json() == {"ok": True}
    assert duplicate.status_code == 409
    assert missing.status_code == 404
    saved = sessions.load("body-withdraw-thread")
    assert saved["messages"][0]["withdrawn"] is True
    assert saved["messages"][0]["withdrawn_at"]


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
        archived = client.patch(
            "/api/sessions/delete-session",
            json={"archived": True},
        )
        deleted = client.delete("/api/sessions/delete-session")
        restored = client.get("/api/sessions/delete-session")

    assert created.status_code == 200
    assert archived.status_code == 200
    assert deleted.status_code == 204
    assert restored.status_code == 410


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


def test_frontend_contains_durable_reapproval_state_machine(tmp_path):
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
    assert "恢复原任务并重新产生一次新审批" in script.text
    assert "resumeInterruptedApproval" in script.text
    assert "旧审批未继承" in script.text
    assert "/api/approvals" in script.text
    assert "requestAnimationFrame" in script.text
    assert "回复中断，可重试" in script.text
    assert ".approval-card" in styles.text


def test_frontend_exposes_runtime_generation_and_safe_config_errors(tmp_path):
    with make_client(tmp_path) as client:
        script = client.get("/static/app.js")
        page = client.get("/")

    assert 'id="model-runtime-status"' in page.text
    assert 'id="provider-circuit-list"' in page.text
    assert "/api/provider-circuits/" in script.text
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
                "model": "qwen3.8-max",
                "decision_model": "qwen3.6-flash",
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
    assert config.json()["decision_model"] == "qwen3.6-flash"
    assert config.json()["routing_mode"] == "balanced"
    assert "test-secret-key" not in config.text
    assert runtime_status.json()["runtime"]["generation"] == 2
    assert runtime_status.json()["runtime"]["phase"] == "ready"
    env_text = (tmp_path / ".env").read_text(encoding="utf-8")
    assert "QWEN_API_KEY=test-secret-key" in env_text
    assert "QWEN_DECISION_MODEL=qwen3.6-flash" in env_text


def test_model_status_explains_effective_runtime_without_implicit_probe(tmp_path):
    with make_client(tmp_path) as client:
        config = client.get("/api/model-config")
        status = client.get("/api/status")

    assert config.status_code == 200
    assert config.json()["model_runtime"]["configured_provider"] == "local"
    assert config.json()["model_runtime"]["availability"] == "local"
    assert config.json()["model_runtime"]["last_probe"] is None
    assert status.json()["model_runtime"] == config.json()["model_runtime"]
    assert config.json()["provider_circuits"] == []
    assert status.json()["provider_circuits"] == []


def test_provider_circuit_status_and_manual_reset_are_local(tmp_path):
    with make_client(tmp_path) as client:
        breaker = client.app.state.container.runtime.provider_circuits
        client.app.state.container.runtime.provider_circuit_keys.add("test-qwen")
        breaker.acquire("test-qwen", "qwen")
        breaker.record_failure("test-qwen", "qwen", RuntimeError("unavailable"))
        config = client.get("/api/model-config")
        reset = client.post("/api/provider-circuits/qwen/reset")

    assert config.json()["provider_circuits"][0]["provider"] == "qwen"
    assert config.json()["provider_circuits"][0]["consecutive_failures"] == 1
    assert reset.status_code == 200
    assert reset.json()["cleared"] == 1
    assert reset.json()["provider_circuits"] == []


def test_dynamic_subagent_api_requires_live_parent_and_inherits_authority(tmp_path):
    with make_client(tmp_path) as client:
        runtime = client.app.state.container.runtime
        authority = {
            "allowed_agents": ["work_agent"],
            "task_permissions": {"revision": 11},
        }
        source = runtime.subagent_store.create(
            logical_id="source", thread_id="thread", parent_run_id="parent-run",
            agent="work_agent", task_type="coding", request="source",
            authority=authority,
        )
        inactive = client.post(
            f"/api/subagents/{source['subagent_id']}/spawn",
            json={"agent": "work_agent", "task_type": "coding", "request": "child"},
        )
        client.app.state.container.run_registry.register(
            "parent-run", threading.Event(), runtime=runtime, generation=1
        )
        spawned = client.post(
            f"/api/subagents/{source['subagent_id']}/spawn",
            json={"agent": "work_agent", "task_type": "coding", "request": "child"},
        )
        denied = client.post(
            f"/api/subagents/{source['subagent_id']}/spawn",
            json={"agent": "creative_agent", "task_type": "writing", "request": "escape"},
        )
        persisted = runtime.subagent_store.get(spawned.json()["subagent_id"])
        client.app.state.container.run_registry.pop("parent-run")

    assert inactive.status_code == 409
    assert spawned.status_code == 201
    assert "authority" not in spawned.json()
    assert persisted["authority"] == authority
    assert denied.status_code == 403


def test_subagent_peer_message_api_rejects_cross_parent(tmp_path):
    with make_client(tmp_path) as client:
        store = client.app.state.container.runtime.subagent_store
        authority = {"allowed_agents": ["work_agent"]}
        sender = store.create(
            logical_id="sender", thread_id="thread", parent_run_id="parent",
            agent="work_agent", task_type="coding", request="send", authority=authority,
        )
        sibling = store.create(
            logical_id="sibling", thread_id="thread", parent_run_id="parent",
            agent="work_agent", task_type="coding", request="receive", authority=authority,
        )
        outsider = store.create(
            logical_id="outsider", thread_id="other", parent_run_id="other",
            agent="work_agent", task_type="coding", request="other", authority=authority,
        )
        delivered = client.post(
            f"/api/subagents/{sender['subagent_id']}/peer-messages",
            json={"recipient_subagent_id": sibling["subagent_id"], "text": "共享发现"},
        )
        denied = client.post(
            f"/api/subagents/{sender['subagent_id']}/peer-messages",
            json={"recipient_subagent_id": outsider["subagent_id"], "text": "越界"},
        )

    assert delivered.status_code == 201
    assert delivered.json()["recipient_subagent_id"] == sibling["subagent_id"]
    assert denied.status_code == 403


def test_explicit_local_model_probe_uses_current_runtime_generation(tmp_path):
    with make_client(tmp_path) as client:
        result = client.post("/api/model-probe")
        config = client.get("/api/model-config")

    assert result.status_code == 200
    assert result.json()["status"] == "available"
    assert result.json()["reason_code"] == "local_runtime_available"
    assert result.json()["generation"] == 1
    assert config.json()["model_runtime"]["last_probe"]["generation"] == 1


def test_memory_management_api_forgets_and_restores_without_rewriting_audit(tmp_path):
    with make_client(tmp_path) as client:
        memory = client.app.state.container.runtime.memory
        memory.add_conversation(
            "请记住这个长期接口约定 MEMORY-API-42，后续项目都要持续遵守这个规则。",
            "analysis",
            "knowledge_agent",
            {"status": "success", "result": "已记录 MEMORY-API-42 接口约定并长期遵守。"},
            thread_id="memory-api-thread",
        )
        before = (tmp_path / "data" / "conversations.jsonl").read_bytes()
        listed = client.get("/api/memories")
        memory_id = listed.json()["items"][0]["memory_id"]
        forgotten = client.post(
            f"/api/memories/{memory_id}/forget",
            json={"reason": "用户明确要求不再召回"},
        )
        hidden = client.get("/api/memories")
        forgotten_list = client.get("/api/memories", params={"status": "forgotten"})
        restored = client.post(f"/api/memories/{memory_id}/restore")
        detail = client.get(f"/api/memories/{memory_id}")

    assert listed.status_code == 200
    assert forgotten.json()["status"] == "forgotten"
    assert (
        forgotten.json()["sidecar_erasure"]
        == "recall_suppressed_not_physically_erased"
    )
    assert hidden.json()["total"] == 0
    assert forgotten_list.json()["items"][0]["memory_id"] == memory_id
    assert restored.json()["status"] == "active"
    assert detail.json()["status"] == "active"
    assert (tmp_path / "data" / "conversations.jsonl").read_bytes() == before
    assert len(
        (tmp_path / "data" / "memory_events.jsonl").read_text(encoding="utf-8").splitlines()
    ) == 2


def test_memory_restore_after_physical_erasure_is_refused_without_rebuild(tmp_path):
    with make_client(tmp_path) as client:
        memory = client.app.state.container.runtime.memory
        memory.add_conversation(
            "请记住这个长期接口约定 MEMORY-ERASE-77，后续项目都要持续遵守这个规则。",
            "analysis",
            "knowledge_agent",
            {"status": "success", "result": "已记录 MEMORY-ERASE-77 接口约定并长期遵守。"},
            thread_id="memory-erase-thread",
        )
        memory_id = client.get("/api/memories").json()["items"][0]["memory_id"]
        forgotten = client.post(
            f"/api/memories/{memory_id}/forget",
            json={"reason": "用户要求物理擦除"},
        )

        class PhysicallyErased:
            def erasure_event(self, _memory_id):
                return {"status": "completed", "memory_id": _memory_id}

            def erasure_states(self):
                return {memory_id: "erased"}

            def erasure_signature(self):
                return (1, 1)

            def reingest(self, _memory_id):
                return False

        memory.vector_memory = PhysicallyErased()
        listed = client.get("/api/memories", params={"status": "forgotten"})
        refused = client.post(f"/api/memories/{memory_id}/restore")

    assert forgotten.json()["status"] == "forgotten"
    assert listed.json()["items"][0]["sidecar_erasure"] == "erased"
    assert refused.status_code == 409
    assert refused.json()["detail"]["code"] == "sidecar_erased_unrecoverable"
    assert memory.get_memory(memory_id)["status"] == "forgotten"


def test_knowledge_management_requires_confirmation_for_authoritative_delete(tmp_path):
    with make_client(tmp_path) as client:
        memory = client.app.state.container.runtime.memory
        memory.add_knowledge("managed-note.md", "# 受管知识\n\n需要显式确认才能删除。")
        listed = client.get("/api/knowledge")
        rejected = client.delete("/api/knowledge/managed-note.md")
        removed = client.delete("/api/knowledge/managed-note.md", params={"confirm": "true"})
        missing = client.get("/api/knowledge")

    assert listed.json()["items"][0]["name"] == "managed-note.md"
    assert rejected.status_code == 409
    assert removed.status_code == 204
    assert missing.json()["total"] == 0


def test_user_profile_field_api_is_versioned_audited_and_conflict_safe(tmp_path):
    with make_client(tmp_path) as client:
        empty = client.get("/api/user-profile")
        created = client.put(
            "/api/user-profile/fields/name",
            json={"value": "大盒子", "expected_revision": 0},
        )
        stale = client.put(
            "/api/user-profile/fields/city",
            json={"value": "合肥", "expected_revision": 0},
        )
        profile = client.get("/api/user-profile")
        unconfirmed = client.delete(
            "/api/user-profile/fields/name",
            params={"expected_revision": 1},
        )
        deleted = client.delete(
            "/api/user-profile/fields/name",
            params={"expected_revision": 1, "confirm": "true"},
        )

    assert empty.json()["revision"] == 0
    assert created.json() == {
        "profile": {"name": "大盒子"},
        "revision": 1,
        "status": "applied",
    }
    assert stale.status_code == 409
    assert stale.json()["detail"]["code"] == "profile_revision_conflict"
    assert stale.json()["detail"]["actual_revision"] == 1
    assert profile.json()["fields"] == [
        {"name": "name", "value": "大盒子", "value_type": "string"}
    ]
    assert profile.json()["events"][0]["operation"] == "update"
    assert "大盒子" not in json.dumps(profile.json()["events"], ensure_ascii=False)
    assert unconfirmed.status_code == 409
    assert deleted.json()["profile"] == {}
    assert deleted.json()["revision"] == 2


def test_user_profile_api_rejects_secret_fields_and_redacts_embedded_values(tmp_path):
    secret = "sk-abcdefghijklmnopqrstuvwxyz123456"
    with make_client(tmp_path) as client:
        rejected = client.put(
            "/api/user-profile/fields/api_key",
            json={"value": secret, "expected_revision": 0},
        )
        saved = client.put(
            "/api/user-profile/fields/setup_note",
            json={"value": f"token={secret}", "expected_revision": 0},
        )
        profile = client.get("/api/user-profile")

    assert rejected.status_code == 422
    assert saved.json()["profile"]["setup_note"] == "token=[REDACTED]"
    assert secret not in profile.text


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
                "model": "qwen3.8-max",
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


def test_qwen_rejects_local_decision_model_id(tmp_path):
    with make_client(tmp_path) as client:
        response = client.put(
            "/api/model-config",
            json={
                "provider": "qwen",
                "model": "qwen3.8-max",
                "decision_model": "local-planner",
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


def test_capability_api_enforces_plugin_trust_lifecycle(tmp_path):
    source = make_plugin_source(tmp_path)
    with make_client(tmp_path) as client:
        permission = client.put(
            "/api/capabilities/permissions",
            json={
                "roots": [str(tmp_path)],
                "command_mode": "controlled",
                "manager_access": True,
            },
        )
        installed = client.post(
            "/api/capabilities/plugins/install",
            json={"source": str(source)},
        )
        plugin_id = installed.json()["id"]
        refused = client.put(
            f"/api/capabilities/plugins/{plugin_id}/enabled",
            json={"enabled": True},
        )
        trusted = client.put(
            f"/api/capabilities/plugins/{plugin_id}/trust",
            json={"trusted": True},
        )
        enabled = client.put(
            f"/api/capabilities/plugins/{plugin_id}/enabled",
            json={"enabled": True},
        )
        snapshot = client.get("/api/capabilities").json()
        removed = client.delete(f"/api/capabilities/plugins/{plugin_id}")

    assert permission.status_code == 200
    assert installed.status_code == 201
    assert installed.json()["trust_status"] == "discovered"
    assert refused.status_code == 409
    assert trusted.json()["trust_status"] == "trusted"
    assert enabled.json()["effective_enabled"] is True
    assert "Web Plugin Skill" in {item["name"] for item in snapshot["skills"]}
    assert any(item["id"] == f"plugin:{plugin_id}" for item in snapshot["inventory"])
    assert [event["action"] for event in snapshot["plugin_events"]] == [
        "install",
        "trust",
        "enable",
    ]
    assert removed.status_code == 200
    assert removed.json()["effective_enabled"] is False


def test_capability_api_requires_separate_hook_definition_trust(tmp_path):
    source = make_plugin_source(tmp_path)
    hooks_dir = source / "hooks"
    hooks_dir.mkdir()
    (source / "hook.py").write_text(
        "import json,sys\njson.load(sys.stdin)\nprint('{}')\n",
        encoding="utf-8",
    )
    (hooks_dir / "hooks.json").write_text(
        json.dumps(
            {
                "hooks": {
                    "UserPromptSubmit": [
                        {
                            "hooks": [
                                {
                                    "type": "command",
                                    "command": f'"{sys.executable}" "{source / "hook.py"}"',
                                }
                            ]
                        }
                    ]
                }
            }
        ),
        encoding="utf-8",
    )
    with make_client(tmp_path) as client:
        client.put(
            "/api/capabilities/permissions",
            json={"roots": [str(tmp_path)], "command_mode": "controlled"},
        )
        installed = client.post(
            "/api/capabilities/plugins/install", json={"source": str(source)}
        ).json()
        client.put(
            f"/api/capabilities/plugins/{installed['id']}/trust",
            json={"trusted": True},
        )
        client.put(
            f"/api/capabilities/plugins/{installed['id']}/enabled",
            json={"enabled": True},
        )
        before = client.get("/api/capabilities").json()
        hook = before["hooks"][0]
        empty = client.put(f"/api/capabilities/hooks/{hook['id']}", json={})
        trusted = client.put(
            f"/api/capabilities/hooks/{hook['id']}", json={"trusted": True}
        )
        after = client.get("/api/capabilities").json()

    assert hook["trust_status"] == "review"
    assert hook["effective_enabled"] is False
    assert empty.status_code == 422
    assert trusted.status_code == 200
    assert trusted.json()["trust_status"] == "trusted"
    assert after["summary"]["hooks_total"] == 1
    assert after["summary"]["hooks_enabled"] == 1


def test_project_hook_layer_api_is_project_scoped_and_hash_bound(tmp_path):
    workspace = tmp_path / "workspace"
    project = workspace / "project"
    config = project / ".codex"
    config.mkdir(parents=True)
    (workspace / "package.json").write_text("{}", encoding="utf-8")
    (project / "package.json").write_text("{}", encoding="utf-8")
    script = project / "hook.py"
    script.write_text(
        "import json,sys\njson.load(sys.stdin)\nprint('{}')\n", encoding="utf-8"
    )
    hook_file = config / "hooks.json"
    hook_file.write_text(
        json.dumps({"hooks": {"UserPromptSubmit": [{"hooks": [{
            "type": "command", "command": f'"{sys.executable}" "{script}"'
        }]}]}}),
        encoding="utf-8",
    )
    settings = Settings(
        _env_file=None,
        llm_provider="local",
        memory_backend="local",
        bigbox_memory_dir=tmp_path / "data",
        agent_workspace=workspace,
        goal_continuation_enabled=False,
    )
    capabilities = CapabilityManager(
        tmp_path / "capabilities.json",
        skill_roots=[],
        runtime_workspace=workspace,
        plugin_roots=[],
        managed_plugin_root=tmp_path / "plugins",
        user_hook_config_root=tmp_path / "empty-user",
    )
    with TestClient(create_app(settings, capability_manager=capabilities)) as client:
        snapshot = client.get(
            "/api/capabilities", params={"project_path": str(project)}
        )
        hook = snapshot.json()["hooks"][0]
        assert snapshot.json()["hook_project_layer"]["trust_status"] == "review"
        trusted_hook = client.put(
            f"/api/capabilities/hooks/{hook['id']}",
            json={"trusted": True, "project_path": str(project)},
        )
        trusted_layer = client.put(
            "/api/capabilities/hooks/project-layer/trust",
            json={"project_path": str(project), "trusted": True},
        )
        active = client.get(
            "/api/capabilities", params={"project_path": str(project)}
        ).json()
        hook_file.write_text(hook_file.read_text(encoding="utf-8") + "\n", encoding="utf-8")
        changed = client.get(
            "/api/capabilities", params={"project_path": str(project)}
        ).json()
        escaped = client.put(
            "/api/capabilities/hooks/project-layer/trust",
            json={"project_path": str(tmp_path.parent), "trusted": True},
        )

    assert trusted_hook.status_code == 200
    assert trusted_layer.status_code == 200
    assert active["hook_project_layer"]["trust_status"] == "trusted"
    assert active["hooks"][0]["effective_enabled"] is True
    assert changed["hook_project_layer"]["trust_status"] == "modified"
    assert changed["hooks"][0]["effective_enabled"] is False
    assert escaped.status_code == 422


def test_hook_debug_api_requires_preview_confirmation_and_authorized_project(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "package.json").write_text("{}", encoding="utf-8")
    user = tmp_path / "user-hooks"
    user.mkdir()
    script = tmp_path / "debug-hook.py"
    script.write_text(
        "import json,sys\ndata=json.load(sys.stdin)\n"
        "print(json.dumps({'debug': data.get('debug'), 'continue': False}))\n",
        encoding="utf-8",
    )
    (user / "hooks.json").write_text(
        json.dumps({"hooks": {"UserPromptSubmit": [{"hooks": [{
            "type": "command", "command": f'"{sys.executable}" "{script}"'
        }]}]}}),
        encoding="utf-8",
    )
    settings = Settings(
        _env_file=None, llm_provider="local", memory_backend="local",
        bigbox_memory_dir=tmp_path / "data", agent_workspace=workspace,
        goal_continuation_enabled=False,
    )
    capabilities = CapabilityManager(
        tmp_path / "capabilities.json", skill_roots=[], runtime_workspace=workspace,
        plugin_roots=[], managed_plugin_root=tmp_path / "plugins",
        user_hook_config_root=user,
    )
    with TestClient(create_app(settings, capability_manager=capabilities)) as client:
        hook = client.get("/api/capabilities").json()["hooks"][0]
        client.put(
            f"/api/capabilities/hooks/{hook['id']}",
            json={"trusted": True, "project_path": str(workspace)},
        )
        preview = client.post(
            f"/api/capabilities/hooks/{hook['id']}/debug-preview",
            json={"project_path": str(workspace), "sample_input": {
                "prompt": "debug", "api_key": "do-not-return"
            }},
        )
        unconfirmed = client.post(
            "/api/capabilities/hooks/debug-execute",
            json={
                "project_path": str(workspace),
                "preview_token": preview.json()["preview_token"],
                "confirmed": False,
            },
        )
        executed = client.post(
            "/api/capabilities/hooks/debug-execute",
            json={
                "project_path": str(workspace),
                "preview_token": preview.json()["preview_token"],
                "confirmed": True,
            },
        )
        escaped = client.post(
            f"/api/capabilities/hooks/{hook['id']}/debug-preview",
            json={"project_path": str(tmp_path.parent)},
        )
        snapshot = client.get("/api/capabilities").json()

    assert preview.status_code == 200
    assert "do-not-return" not in json.dumps(preview.json())
    assert unconfirmed.status_code == 422
    assert executed.status_code == 200
    assert executed.json()["output"]["continue"] is False
    assert executed.json()["control_effects_applied"] is False
    assert escaped.status_code == 422
    assert snapshot["hook_events"][0]["execution_kind"] == "debug"


def test_marketplace_install_api_keeps_new_plugin_untrusted_and_disabled(tmp_path):
    market_root = tmp_path / "market"
    make_plugin_source(market_root)
    marketplace = market_root / "marketplace.json"
    marketplace.write_text(
        json.dumps(
            {
                "name": "web-market",
                "plugins": [
                    {
                        "name": "web-plugin",
                        "source": "./source-plugin",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    with make_client(tmp_path) as client:
        client.put(
            "/api/capabilities/permissions",
            json={
                "roots": [str(tmp_path)],
                "command_mode": "controlled",
                "manager_access": True,
            },
        )
        response = client.post(
            "/api/capabilities/plugins/install-marketplace",
            json={
                "marketplace_path": str(marketplace),
                "plugin_name": "web-plugin",
            },
        )

    assert response.status_code == 201
    assert response.json()["name"] == "Web Plugin"
    assert response.json()["trust_status"] == "discovered"
    assert response.json()["effective_enabled"] is False


def test_plugin_publisher_api_rotates_key_without_exposing_material(tmp_path):
    public = Ed25519PrivateKey.generate().public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    encoded = base64.b64encode(public).decode()
    with make_client(tmp_path) as client:
        original_runtime = client.app.state.container.runtime
        created = client.post(
            "/api/capabilities/plugin-publishers",
            json={"label": "Release key", "public_key": encoded},
        )
        key_id = created.json()["key_id"]
        after_add = client.app.state.container.runtime
        snapshot = client.get("/api/capabilities")
        revoked = client.request(
            "DELETE",
            f"/api/capabilities/plugin-publishers/{key_id}",
            json={"confirmed": True},
        )
        after_revoke = client.app.state.container.runtime

    assert created.status_code == 201
    assert encoded not in created.text
    assert encoded not in snapshot.text
    assert snapshot.json()["plugin_publishers"][0]["enabled"] == 1
    assert revoked.status_code == 200
    assert revoked.json()["enabled"] == 0
    assert original_runtime is not after_add
    assert after_add is not after_revoke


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


def test_plan_build_mode_is_persisted_and_enforced_as_task_state(tmp_path):
    thread_id = "plan-mode-thread"
    with make_client(tmp_path) as client:
        selected = client.put(
            f"/api/sessions/{thread_id}/mode",
            json={"mode": "plan"},
        )
        response = client.post(
            "/api/chat",
            json={"thread_id": thread_id, "message": "修改 README 并运行测试"},
        )
        session = client.get(f"/api/sessions/{thread_id}").json()
        forked = client.post(
            f"/api/sessions/{thread_id}/fork",
            json={"thread_id": "plan-mode-fork"},
        )

    assert selected.status_code == 200
    assert selected.json()["metadata"]["collaboration_mode"] == "plan"
    assert response.status_code == 200
    assert response.json()["collaboration_mode"] == "plan"
    assert response.json()["output"]["collaboration_mode"] == "plan"
    assert session["metadata"]["collaboration_mode"] == "plan"
    assert session["state"]["collaboration_mode"] == "plan"
    assert forked.json()["metadata"]["collaboration_mode"] == "plan"


def test_collaboration_mode_cannot_change_while_task_is_active(tmp_path):
    with make_client(tmp_path) as client:
        client.app.state.message_queue.begin_run("busy-mode-thread")
        response = client.put(
            "/api/sessions/busy-mode-thread/mode",
            json={"mode": "plan"},
        )
        client.app.state.message_queue.finish_run("busy-mode-thread")

    assert response.status_code == 409
    assert "cannot change" in response.json()["detail"]


def test_collaboration_mode_cannot_change_with_recoverable_checkpoint(tmp_path):
    with make_client(tmp_path) as client:
        checkpoints = client.app.state.container.runtime.checkpoints

        async def mark_recoverable():
            await checkpoints.record_run(
                checkpoint_thread_id="recoverable-mode-thread:run-1",
                conversation_thread_id="recoverable-mode-thread",
                run_id="recoverable-mode-run-1",
                status="recoverable",
            )

        client.portal.call(mark_recoverable)
        response = client.put(
            "/api/sessions/recoverable-mode-thread/mode",
            json={"mode": "plan"},
        )

    assert response.status_code == 409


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
                "execution_owner": "manager",
            },
        )
        snapshot = client.get("/api/capabilities")

    assert response.status_code == 200
    assert response.json()["command_mode"] == "full"
    assert response.json()["roots_source"] == "configured"
    assert response.json()["execution_owner"] == "manager"
    assert snapshot.json()["permissions"]["roots"] == [str(allowed.resolve())]


def test_task_permission_api_persists_forks_and_clears_narrowing_overlay(tmp_path):
    with make_client(tmp_path) as client:
        workspace = client.get("/api/capabilities").json()["runtime_workspace"]
        saved = client.put(
            "/api/sessions/task-rules/permissions",
            json={
                "roots": [workspace],
                "denied_paths": ["private/**"],
                "read_only_paths": ["docs/**"],
                "allowed_commands": [["python", "-m", "pytest"]],
                "denied_commands": [["git", "push"]],
            },
        )
        run = client.post(
            "/api/chat",
            json={"thread_id": "task-rules", "message": "检查当前任务"},
        )
        during = client.get("/api/sessions/task-rules").json()
        history_item = next(
            item
            for item in client.get("/api/history").json()["items"]
            if item["thread_id"] == "task-rules"
        )
        forked = client.post(
            "/api/sessions/task-rules/fork",
            json={"thread_id": "task-rules-fork"},
        )
        cleared = client.delete("/api/sessions/task-rules/permissions")
        source = client.get("/api/sessions/task-rules").json()
        child = client.get("/api/sessions/task-rules-fork").json()

    assert saved.status_code == 200
    policy = saved.json()["metadata"]["task_permissions"]
    assert policy["roots"] == [str(Path(workspace).resolve())]
    assert policy["denied_paths"] == ["private/**"]
    assert policy["revision"]
    assert run.status_code == 200
    assert during["state"]["task_permissions"]["revision"] == policy["revision"]
    assert history_item["task_permissions_active"] is True
    assert history_item["task_permissions_revision"] == policy["revision"]
    assert forked.status_code == 201
    assert child["metadata"]["task_permissions"] == policy
    assert cleared.status_code == 200
    assert source["metadata"]["task_permissions"]["denied_paths"] == []


def test_task_permission_api_rejects_expansion_and_busy_or_recoverable_changes(
    tmp_path,
):
    outside = tmp_path / "outside-global-root"
    outside.mkdir()
    with make_client(tmp_path) as client:
        expanded = client.put(
            "/api/sessions/expanded-rules/permissions",
            json={"roots": [str(outside)]},
        )
        client.app.state.message_queue.begin_run("busy-rules")
        busy = client.put(
            "/api/sessions/busy-rules/permissions",
            json={"denied_paths": ["private/**"]},
        )
        client.app.state.message_queue.finish_run("busy-rules")
        checkpoints = client.app.state.container.runtime.checkpoints

        async def mark_recoverable():
            await checkpoints.record_run(
                checkpoint_thread_id="recoverable-rules:run-1",
                conversation_thread_id="recoverable-rules",
                run_id="run-1",
                status="recoverable",
            )

        client.portal.call(mark_recoverable)
        recoverable = client.delete(
            "/api/sessions/recoverable-rules/permissions"
        )

    assert expanded.status_code == 422
    assert "outside global authorization" in expanded.json()["detail"]
    assert busy.status_code == 409
    assert recoverable.status_code == 409


def test_session_api_projects_corrupt_task_permissions_fail_closed(tmp_path):
    with make_client(tmp_path) as client:
        sessions = client.app.state.container.runtime.context_engine.sessions
        sessions.set_task_permissions(
            "corrupt-task-rules",
            {
                "roots": "not-a-list",
                "denied_paths": ["private/**"],
            },
        )
        restored = client.get("/api/sessions/corrupt-task-rules")
        history_item = next(
            item
            for item in client.get("/api/history").json()["items"]
            if item["thread_id"] == "corrupt-task-rules"
        )

    policy = restored.json()["metadata"]["task_permissions"]
    assert restored.status_code == 200
    assert policy["rules_status"] == "invalid_blocked"
    assert policy["roots"] == []
    assert policy["denied_paths"] == []
    assert policy["revision"]
    assert history_item["task_permissions_active"] is True
    assert history_item["task_permissions_revision"] == policy["revision"]


def test_task_permissions_flow_through_ag_ui_and_queued_chat(tmp_path):
    with make_client(tmp_path) as client:
        for thread_id in ("task-rules-ag-ui", "task-rules-queue"):
            saved = client.put(
                f"/api/sessions/{thread_id}/permissions",
                json={"denied_paths": ["private/**"]},
            )
            assert saved.status_code == 200
        ag_ui = client.post(
            "/api/ag-ui",
            json={
                "threadId": "task-rules-ag-ui",
                "runId": "task-rules-ag-ui-run",
                "state": {},
                "messages": [
                    {
                        "id": "task-rules-ag-ui-user",
                        "role": "user",
                        "content": "检查权限",
                    }
                ],
                "tools": [],
                "context": [],
                "forwardedProps": {},
            },
        )
        queued = client.post(
            "/api/chat/queue",
            json={
                "session_id": "task-rules-queue",
                "message": "检查权限",
            },
        )
        ag_ui_session = client.get("/api/sessions/task-rules-ag-ui").json()
        queue_session = client.get("/api/sessions/task-rules-queue").json()

    assert ag_ui.status_code == 200
    assert queued.status_code == 200
    assert ag_ui_session["state"]["task_permissions"]["denied_paths"] == [
        "private/**"
    ]
    assert queue_session["state"]["task_permissions"]["denied_paths"] == [
        "private/**"
    ]


def test_task_permission_simulation_uses_saved_rules_without_side_effects(tmp_path):
    with make_client(tmp_path) as client:
        saved = client.put(
            "/api/sessions/simulated-rules/permissions",
            json={"denied_paths": ["private/**"]},
        )
        simulated = client.post(
            "/api/sessions/simulated-rules/permission-simulations",
            json={
                "tool_name": "read_workspace_file",
                "path": "private/data.txt",
            },
        )
        session = client.get("/api/sessions/simulated-rules")

    assert saved.status_code == 200
    assert simulated.status_code == 200
    result = simulated.json()
    assert result["simulation_only"] is True
    assert result["allowed"] is False
    assert result["decision"]["scope"] == "task"
    assert result["decision"]["code"] == "path_denied"
    assert result["exception_eligible"] is True
    assert session.json()["messages"] == []
    assert "private/**" not in str(result)


def test_permission_history_filters_server_side_and_drops_tampered_values(tmp_path):
    safe = {
        "event_id": f"permission_{'a' * 32}",
        "run_sha256": "d" * 64,
        "occurred_at": 100.0,
        "tool": "read_workspace_file",
        "code": "path_denied",
        "scope": "task",
        "category": "path",
        "operation": "read",
        "rule_sha256": "b" * 64,
        "outcome": "exception_approved",
        "arguments": {"relative_path": "private/secret.txt"},
    }
    other = {
        **safe,
        "event_id": f"permission_{'c' * 32}",
        "run_sha256": "e" * 64,
        "occurred_at": 200.0,
        "scope": "global",
        "outcome": "blocked",
    }
    with make_client(tmp_path) as client:
        sessions = client.app.state.container.runtime.context_engine.sessions
        sessions.save(
            "permission-history",
            [],
            {"permission_events": [safe, other, {"event_id": "malformed"}]},
        )
        response = client.get(
            "/api/sessions/permission-history/permission-events",
            params={"scope": "task", "outcome": "exception_approved"},
        )

    assert response.status_code == 200
    payload = response.json()
    assert payload["count"] == 1
    assert payload["items"][0]["event_id"] == safe["event_id"]
    assert "arguments" not in payload["items"][0]
    assert "private" not in str(payload)


def test_permission_api_persists_granular_rules_and_value_free_audit(tmp_path):
    allowed = tmp_path / "workspace"
    allowed.mkdir()
    with make_client(tmp_path) as client:
        response = client.put(
            "/api/capabilities/permissions",
            json={
                "roots": [str(allowed)],
                "command_mode": "controlled",
                "manager_access": True,
                "execution_owner": "manager",
                "denied_paths": ["private/**"],
                "read_only_paths": ["docs/**"],
                "allowed_commands": [["python", "-m", "pytest"]],
                "denied_commands": [["git", "push"]],
            },
        )
        snapshot = client.get("/api/capabilities")
        mcp_bridge = client.app.state.container.runtime.mcp_bridge

    assert response.status_code == 200
    assert response.json()["denied_paths"] == ["private/**"]
    assert response.json()["allowed_commands"] == [["python", "-m", "pytest"]]
    assert snapshot.json()["permission_events"][0]["counts"] == {
        "roots": 1,
        "denied_paths": 1,
        "read_only_paths": 1,
        "allowed_commands": 1,
        "denied_commands": 1,
    }
    assert "private" not in str(snapshot.json()["permission_events"])
    assert "pytest" not in str(snapshot.json()["permission_events"])
    assert mcp_bridge is None


def test_permission_api_switches_execution_owner_and_rejects_toolless_manager(tmp_path):
    with make_client(tmp_path) as client:
        work = client.put(
            "/api/capabilities/permissions",
            json={
                "roots": [],
                "command_mode": "controlled",
                "manager_access": False,
                "execution_owner": "work",
            },
        )
        invalid = client.put(
            "/api/capabilities/permissions",
            json={
                "roots": [],
                "command_mode": "controlled",
                "manager_access": False,
                "execution_owner": "manager",
            },
        )
        snapshot = client.get("/api/capabilities")

    assert work.status_code == 200
    assert work.json()["execution_owner"] == "work"
    assert work.json()["runtime_transition"]["status"] == "applied"
    assert invalid.status_code == 422
    assert snapshot.json()["permissions"]["execution_owner"] == "work"


def test_runtime_read_lease_defers_permission_rebuild_until_response_finishes(tmp_path):
    entered = threading.Event()
    release = threading.Event()
    result = {}
    with make_client(tmp_path) as client:
        runtime = client.app.state.container.runtime
        runtime.context_engine.sessions.save("lease-thread", [], {})
        original_current = runtime.goal_store.current

        def blocking_current(thread_id, *args, **kwargs):
            entered.set()
            assert release.wait(timeout=5)
            return original_current(thread_id, *args, **kwargs)

        runtime.goal_store.current = blocking_current

        reader = threading.Thread(
            target=lambda: result.setdefault(
                "response", client.get("/api/sessions/lease-thread")
            )
        )
        reader.start()
        assert entered.wait(timeout=5)
        changed = client.put(
            "/api/capabilities/permissions",
            json={
                "roots": [],
                "command_mode": "controlled",
                "manager_access": True,
                "execution_owner": "manager",
            },
        )
        release.set()
        reader.join(timeout=10)

    assert changed.status_code == 200
    assert changed.json()["runtime_transition"]["status"] == "deferred"
    assert result["response"].status_code == 200
    assert client.app.state.container.diagnostics()["active_leases"] == 0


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

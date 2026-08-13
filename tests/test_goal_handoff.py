import sqlite3
from copy import deepcopy
from types import SimpleNamespace

import pytest

from context.session_store import SessionStore
from core.goal_handoff import (
    GoalHandoffError,
    build_goal_handoff_bundle,
    verify_goal_handoff_bundle,
)
from core.goal_handoff_lifecycle import recover_goal_handoff_imports
from core.goals import GoalStore, GoalTransitionError
from core.session_handoff import build_handoff_bundle, destination_thread_id


def _session_bundle():
    host_id = "host_" + "1" * 32
    return build_handoff_bundle(
        {
            "thread_id": "source-task",
            "messages": [{"role": "user", "content": "继续完成目标"}],
            "metadata": {"title": "长期任务", "collaboration_mode": "build"},
            "updated_at": "2026-08-12T00:00:00+00:00",
        },
        source_host_id=host_id,
        project_context={
            "project_id": "project_" + "2" * 32,
            "project_host_id": host_id,
            "portable_key": "git_" + "3" * 64,
            "relative_path": ".",
            "selected_files": [],
        },
    )


def _goal(revision=1):
    return {
        "goal_id": "goal_" + "4" * 32,
        "objective": "完成完整迁移",
        "success_criteria": ["测试通过", "目标机可以继续"],
        "constraints": ["不得复制 checkpoint"],
        "status": "active",
        "revision": revision,
        "auto_continue": True,
    }


def _bundle(goal=None):
    return build_goal_handoff_bundle(
        session_bundle=_session_bundle(),
        goal=goal or _goal(),
        recent_evidence=[
            {
                "kind": "test",
                "status": "success",
                "passed": True,
                "path": r"C:\\private\\report.xml",
                "output": "secret tool output",
            }
        ],
        recoverable_boundary={"status": "recoverable", "last_node": "work_agent"},
    )


def test_goal_handoff_is_semantic_and_excludes_runtime_state():
    bundle = _bundle()

    assert verify_goal_handoff_bundle(bundle) == bundle
    assert bundle["execution_boundary"] == {
        "kind": "semantic_restart",
        "source_checkpoint_status": "recoverable",
        "last_node": "work_agent",
    }
    assert bundle["goal"]["evidence_receipts"] == [
        {"index": 0, "kind": "test", "status": "success", "passed": True}
    ]
    serialized = str(bundle)
    assert "checkpoint_thread_id" not in serialized
    assert "continuation_run_id" not in serialized
    assert "secret tool output" not in serialized
    assert r"C:\\private" not in serialized


def test_goal_handoff_rejects_tampering_and_unknown_runtime_fields():
    tampered = deepcopy(_bundle())
    tampered["goal"]["objective"] = "changed"
    with pytest.raises(GoalHandoffError, match="integrity"):
        verify_goal_handoff_bundle(tampered)

    unknown = deepcopy(_bundle())
    unknown["checkpoint"] = {"channel_values": {"secret": True}}
    with pytest.raises(GoalHandoffError, match="schema"):
        verify_goal_handoff_bundle(unknown)


def test_goal_store_prepares_once_and_imports_paused_idempotently(tmp_path):
    source = GoalStore(tmp_path / "source-goals.sqlite")
    created = source.create(
        "source-task",
        "完成完整迁移",
        success_criteria=["测试通过", "目标机可以继续"],
        constraints=["不得复制 checkpoint"],
    )
    bundle = _bundle({**_goal(), "goal_id": created["goal_id"]})

    prepared, exact = source.prepare_handoff_export(
        "source-task",
        bundle=bundle,
        expected_goal_revision=created["revision"],
        session_source_revision=bundle["session_bundle"]["source_revision"],
    )
    retry = source.latest_handoff_export(
        "source-task",
        goal_revision=prepared["revision"],
        session_source_revision=bundle["session_bundle"]["source_revision"],
    )

    assert prepared["status"] == "paused"
    assert prepared["continuation_status"] == "paused"
    assert exact == retry == bundle
    assert source.events(created["goal_id"])[-1]["event_type"] == "handoff_exported"

    source.erase_thread("source-task")
    source.close()
    with sqlite3.connect(tmp_path / "source-goals.sqlite") as connection:
        export_count = connection.execute(
            "SELECT COUNT(*) FROM goal_handoff_exports"
        ).fetchone()[0]
    assert export_count == 0

    target = GoalStore(tmp_path / "target-goals.sqlite")
    imported, was_created = target.import_handoff("target-task", bundle=bundle)
    again, created_again = target.import_handoff("target-task", bundle=bundle)

    assert was_created is True
    assert created_again is False
    assert again == imported
    assert imported["status"] == "paused"
    assert imported["continuation_status"] == "paused"
    assert imported["handoff_source_status"] == "active"
    assert imported["continuation_run_id"] is None

    target.create("occupied", "existing")
    with pytest.raises(GoalTransitionError, match="unfinished"):
        target.import_handoff("occupied", bundle={**bundle, "transfer_id": "other"})


def test_pending_goal_handoff_recovers_across_store_restart(tmp_path):
    bundle = _bundle()
    sessions_path = tmp_path / "sessions"
    goals_path = tmp_path / "goals.sqlite"
    sessions = SessionStore(sessions_path)
    thread_id = destination_thread_id(bundle["session_bundle"])
    sessions.import_handoff(
        thread_id,
        bundle=bundle["session_bundle"],
        project_context={"project_name": "local", "project_path": str(tmp_path)},
        goal_handoff=bundle,
    )
    sessions = SessionStore(sessions_path)
    goals = GoalStore(goals_path)
    runtime = SimpleNamespace(
        context_engine=SimpleNamespace(sessions=sessions),
        goal_store=goals,
    )

    recovered = recover_goal_handoff_imports(runtime)
    recovered_again = recover_goal_handoff_imports(runtime)
    saved = sessions.load(thread_id)
    goal = goals.unfinished(thread_id)

    assert recovered == {"recovered": 1, "conflicts": 0, "invalid": 0}
    assert recovered_again == {"recovered": 0, "conflicts": 0, "invalid": 0}
    assert saved["metadata"]["goal_handoff_status"] == "complete"
    assert "goal_handoff_pending" not in saved["state"]
    assert goal["status"] == "paused"


def test_conflicting_recovery_waits_for_explicit_retry(tmp_path):
    bundle = _bundle()
    sessions = SessionStore(tmp_path / "sessions")
    goals = GoalStore(tmp_path / "goals.sqlite")
    thread_id = destination_thread_id(bundle["session_bundle"])
    sessions.import_handoff(
        thread_id,
        bundle=bundle["session_bundle"],
        project_context={"project_name": "local", "project_path": str(tmp_path)},
        goal_handoff=bundle,
    )
    original = goals.create(thread_id, "目标机原有目标")
    runtime = SimpleNamespace(
        context_engine=SimpleNamespace(sessions=sessions),
        goal_store=goals,
    )

    conflicted = recover_goal_handoff_imports(runtime)
    no_implicit_retry = recover_goal_handoff_imports(runtime)

    assert conflicted == {"recovered": 0, "conflicts": 1, "invalid": 0}
    assert no_implicit_retry == {"recovered": 0, "conflicts": 0, "invalid": 0}
    assert sessions.load(thread_id)["metadata"]["goal_handoff_status"] == "conflict"
    assert goals.unfinished(thread_id)["goal_id"] == original["goal_id"]


def test_pending_recovery_uses_summary_index_before_loading_session_content(
    monkeypatch,
    tmp_path,
):
    bundle = _bundle()
    sessions = SessionStore(tmp_path / "sessions")
    for index in range(40):
        sessions.save(
            f"normal-{index}",
            [{"role": "user", "content": "large" * 1_000}],
            {},
        )
    thread_id = destination_thread_id(bundle["session_bundle"])
    sessions.import_handoff(
        thread_id,
        bundle=bundle["session_bundle"],
        project_context={"project_name": "local", "project_path": str(tmp_path)},
        goal_handoff=bundle,
    )
    loaded = []
    original_load = sessions.load

    def record_load(candidate):
        loaded.append(candidate)
        return original_load(candidate)

    monkeypatch.setattr(sessions, "load", record_load)

    pending = sessions.pending_goal_handoffs()

    assert [item[0] for item in pending] == [thread_id]
    assert loaded == [thread_id]

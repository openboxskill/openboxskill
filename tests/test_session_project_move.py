import asyncio
from types import SimpleNamespace

import pytest

from context.message_queue import MessageQueue
from context.session_store import SessionStore
from core.automations import AutomationStore
from core.goals import GoalStore
from core.session_project_move import (
    SessionProjectMoveLinkedAutomations,
    SessionProjectMoveLinkedGoal,
    SessionProjectMoveLinkedWorktrees,
    SessionProjectMoveRecoverable,
    move_session_project,
    orchestrate_session_project_move,
)


class _Checkpoints:
    def __init__(self, open_run=False):
        self.open_run = open_run

    async def conversation_has_open_run(self, _thread_id):
        return self.open_run


class _Catalog:
    def normalize_context(self, value):
        return dict(value or {})


def _fixture(tmp_path, *, open_run=False, goal=None, automations=None, worktrees=None):
    sessions = SessionStore(tmp_path / "sessions")
    source = {
        "project_id": "project_" + "1" * 32,
        "project_path": str(tmp_path / "source"),
    }
    saved = sessions.save(
        "thread",
        [{"id": "message", "role": "user", "content": "keep"}],
        {"project_context": source},
    )
    runtime = SimpleNamespace(
        context_engine=SimpleNamespace(sessions=sessions),
        checkpoints=_Checkpoints(open_run),
        goal_store=SimpleNamespace(unfinished=lambda _thread_id: goal),
    )
    container = SimpleNamespace(
        automation_store=SimpleNamespace(
            for_thread=lambda _thread_id: list(automations or [])
        ),
        worktree_manager=SimpleNamespace(
            list=lambda owner_id=None: list(worktrees or [])
        ),
    )
    return sessions, saved, runtime, container


@pytest.mark.parametrize(
    ("fixture_kwargs", "error_type"),
    [
        ({"open_run": True}, SessionProjectMoveRecoverable),
        ({"goal": {"status": "active"}}, SessionProjectMoveLinkedGoal),
        ({"automations": [{"automation_id": "one"}]}, SessionProjectMoveLinkedAutomations),
        (
            {"worktrees": [{"owner_type": "task", "status": "active"}]},
            SessionProjectMoveLinkedWorktrees,
        ),
    ],
)
def test_project_move_blocks_all_project_bound_lifecycle_state(
    tmp_path,
    fixture_kwargs,
    error_type,
):
    sessions, saved, runtime, container = _fixture(tmp_path, **fixture_kwargs)
    queue = MessageQueue()

    with pytest.raises(error_type):
        asyncio.run(
            move_session_project(
                container=container,
                message_queue=queue,
                project_catalog=_Catalog(),
                thread_id="thread",
                move_id="project_move_" + "a" * 32,
                expected_updated_at=saved["updated_at"],
                target_reference={
                    "project_id": "project_" + "2" * 32,
                    "project_path": str(tmp_path / "target"),
                },
                runtime=runtime,
            )
        )

    assert queue.is_mutating("thread") is False
    assert sessions.load("thread")["state"]["project_context"]["project_id"].endswith(
        "1" * 32
    )


def test_removed_worktree_does_not_block_project_move(tmp_path):
    _sessions, saved, runtime, container = _fixture(
        tmp_path,
        worktrees=[{"owner_type": "task", "status": "removed"}],
    )
    queue = MessageQueue()

    moved, changed = asyncio.run(
        move_session_project(
            container=container,
            message_queue=queue,
            project_catalog=_Catalog(),
            thread_id="thread",
            move_id="project_move_" + "b" * 32,
            expected_updated_at=saved["updated_at"],
            target_reference={
                "project_id": "project_" + "2" * 32,
                "project_path": str(tmp_path / "target"),
            },
            runtime=runtime,
        )
    )

    assert changed is True
    assert moved["metadata"]["collaboration_mode"] == "plan"


def _orchestration_fixture(tmp_path, *, with_goal=True):
    sessions = SessionStore(tmp_path / "orchestration-sessions")
    source = {
        "project_id": "project_" + "1" * 32,
        "project_path": str(tmp_path / "source"),
    }
    saved = sessions.save("thread", [], {"project_context": source})
    goals = GoalStore(tmp_path / "orchestration-goals.sqlite")
    if with_goal:
        goals.create("thread", "跨项目目标")
    automations = AutomationStore(tmp_path / "orchestration-automations.sqlite")
    automation = automations.create(
        name="跨项目自动任务",
        prompt="继续执行",
        thread_id="thread",
        schedule={"kind": "interval", "every": 1, "unit": "hours"},
        timezone="Asia/Shanghai",
        project_context=source,
    )
    runtime = SimpleNamespace(
        context_engine=SimpleNamespace(sessions=sessions),
        checkpoints=_Checkpoints(False),
        goal_store=goals,
    )
    container = SimpleNamespace(
        automation_store=automations,
        worktree_manager=SimpleNamespace(list=lambda owner_id=None: []),
    )
    return sessions, saved, goals, automations, automation, runtime, container


def test_orchestrated_move_retries_after_failure_before_session_write(
    tmp_path,
    monkeypatch,
):
    sessions, saved, goals, automations, automation, runtime, container = (
        _orchestration_fixture(tmp_path)
    )
    queue = MessageQueue()
    original_move = sessions.move_project
    monkeypatch.setattr(
        sessions,
        "move_project",
        lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("write failed")),
    )
    arguments = {
        "container": container,
        "message_queue": queue,
        "project_catalog": _Catalog(),
        "thread_id": "thread",
        "move_id": "project_move_" + "e" * 32,
        "expected_updated_at": saved["updated_at"],
        "target_reference": {
            "project_id": "project_" + "2" * 32,
            "project_path": str(tmp_path / "target"),
        },
        "semantic_restart_goal": True,
        "retarget_automations": True,
        "remove_clean_worktrees": False,
        "runtime": runtime,
    }

    with pytest.raises(RuntimeError, match="write failed"):
        asyncio.run(orchestrate_session_project_move(**arguments))
    prepared_goal = goals.unfinished("thread")
    prepared_revision = prepared_goal["revision"]
    assert prepared_goal["status"] == "paused"
    assert automations.get(automation["automation_id"])["status"] == "paused"
    assert sessions.load("thread")["state"]["project_context"]["project_id"].endswith(
        "1" * 32
    )

    monkeypatch.setattr(sessions, "move_project", original_move)
    result = asyncio.run(orchestrate_session_project_move(**arguments))

    assert result["changed"] is True
    assert goals.unfinished("thread")["revision"] == prepared_revision
    assert automations.get(automation["automation_id"])["status"] == "active"


def test_orchestrated_move_exact_retry_finishes_automation_after_crash(
    tmp_path,
    monkeypatch,
):
    sessions, saved, _goals, automations, automation, runtime, container = (
        _orchestration_fixture(tmp_path, with_goal=False)
    )
    queue = MessageQueue()
    original_finalize = automations.finalize_project_move
    monkeypatch.setattr(
        automations,
        "finalize_project_move",
        lambda _move_id: (_ for _ in ()).throw(RuntimeError("finalize failed")),
    )
    arguments = {
        "container": container,
        "message_queue": queue,
        "project_catalog": _Catalog(),
        "thread_id": "thread",
        "move_id": "project_move_" + "f" * 32,
        "expected_updated_at": saved["updated_at"],
        "target_reference": {
            "project_id": "project_" + "2" * 32,
            "project_path": str(tmp_path / "target"),
        },
        "semantic_restart_goal": False,
        "retarget_automations": True,
        "remove_clean_worktrees": False,
        "runtime": runtime,
    }

    with pytest.raises(RuntimeError, match="finalize failed"):
        asyncio.run(orchestrate_session_project_move(**arguments))
    assert sessions.load("thread")["metadata"]["project_move_id"] == arguments["move_id"]
    assert automations.get(automation["automation_id"])["status"] == "paused"

    monkeypatch.setattr(automations, "finalize_project_move", original_finalize)
    retried = asyncio.run(orchestrate_session_project_move(**arguments))

    assert retried["changed"] is False
    assert automations.get(automation["automation_id"])["status"] == "active"


def test_orchestrated_move_removes_clean_worktree_but_preserves_branch(tmp_path):
    sessions = SessionStore(tmp_path / "clean-worktree-sessions")
    saved = sessions.save(
        "thread",
        [],
        {"project_context": {"project_id": "project_" + "1" * 32}},
    )
    removed = []
    worktree = {
        "worktree_id": "worktree_clean",
        "owner_type": "task",
        "status": "active",
        "dirty": False,
        "branch": "bigbox/task-clean",
    }

    def list_worktrees(owner_id=None):
        return [] if removed else [worktree]

    def remove_worktree(worktree_id, *, delete_branch=False):
        removed.append({"worktree_id": worktree_id, "delete_branch": delete_branch})
        return {**worktree, "status": "removed"}

    runtime = SimpleNamespace(
        context_engine=SimpleNamespace(sessions=sessions),
        checkpoints=_Checkpoints(False),
        goal_store=SimpleNamespace(unfinished=lambda _thread_id: None),
    )
    container = SimpleNamespace(
        automation_store=SimpleNamespace(
            for_thread=lambda _thread_id: [],
            finalize_project_move=lambda _move_id: [],
        ),
        worktree_manager=SimpleNamespace(
            list=list_worktrees,
            remove=remove_worktree,
        ),
    )

    result = asyncio.run(
        orchestrate_session_project_move(
            container=container,
            message_queue=MessageQueue(),
            project_catalog=_Catalog(),
            thread_id="thread",
            move_id="project_move_" + "7" * 32,
            expected_updated_at=saved["updated_at"],
            target_reference={"project_id": "project_" + "2" * 32},
            semantic_restart_goal=False,
            retarget_automations=False,
            remove_clean_worktrees=True,
            runtime=runtime,
        )
    )

    assert result["removed_worktree_ids"] == ["worktree_clean"]
    assert removed == [{"worktree_id": "worktree_clean", "delete_branch": False}]

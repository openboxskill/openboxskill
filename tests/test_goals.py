import sqlite3
from datetime import UTC, datetime, timedelta

import pytest

from core.goals import GoalStore, GoalTransitionError


def test_goal_store_migrates_pre_handoff_database(tmp_path):
    path = tmp_path / "goals.sqlite"
    store = GoalStore(path)
    store.create("thread-1", "保留旧目标")
    store.close()
    lifecycle_columns = (
        "handoff_transfer_id",
        "handoff_source_host_id",
        "handoff_source_goal_id",
        "handoff_source_revision",
        "handoff_source_status",
        "handoff_imported_at",
        "project_move_id",
        "project_move_source_project_id",
        "project_move_target_project_id",
        "project_moved_at",
    )
    with sqlite3.connect(path) as connection:
        connection.execute("DROP INDEX ux_goals_handoff_transfer")
        for column in lifecycle_columns:
            connection.execute(f"ALTER TABLE goals DROP COLUMN {column}")

    reopened = GoalStore(path)
    with sqlite3.connect(path) as connection:
        columns = {row[1] for row in connection.execute("PRAGMA table_info(goals)")}

    assert set(lifecycle_columns) <= columns
    assert reopened.unfinished("thread-1")["objective"] == "保留旧目标"
    reopened.close()


def test_goal_lifecycle_persists_and_audits(tmp_path):
    path = tmp_path / "goals.sqlite"
    store = GoalStore(path)
    created = store.create(
        "thread-1",
        "完成发布",
        success_criteria=["测试通过", "生成交付物"],
        constraints=["不删除用户文件"],
    )
    paused = store.pause("thread-1")
    edited = store.edit("thread-1", objective="完成安全发布")
    resumed = store.resume("thread-1")
    store.record_run(
        "thread-1",
        run_id="run-1",
        status="success",
        evidence=[{"kind": "test", "passed": True}],
    )
    completed = store.complete(
        "thread-1",
        evidence=[{"kind": "test", "passed": True}],
        reason="criteria verified",
    )
    goal_id = created["goal_id"]
    store.close()

    reopened = GoalStore(path)
    persisted = reopened.current("thread-1")
    events = reopened.events(goal_id)
    reopened.close()

    assert paused["status"] == "paused"
    assert edited["objective"] == "完成安全发布"
    assert resumed["status"] == "active"
    assert completed["status"] == "complete"
    assert persisted["last_run_id"] == "run-1"
    assert [event["event_type"] for event in events] == [
        "created", "paused", "edited", "resumed", "run_recorded", "completed"
    ]


def test_goal_project_move_is_semantic_restart_and_idempotent(tmp_path):
    store = GoalStore(tmp_path / "goals.sqlite")
    created = store.create(
        "move-thread",
        "完成跨项目目标",
        success_criteria=["新项目测试通过"],
        constraints=["保留目标合同"],
    )
    store.record_run(
        "move-thread",
        run_id="old-run",
        status="success",
        evidence=[{"kind": "old-project"}],
    )
    move_id = "project_move_" + "a" * 32

    moved, changed = store.prepare_project_move(
        "move-thread",
        move_id=move_id,
        source_project_id="project_" + "1" * 32,
        target_project_id="project_" + "2" * 32,
    )
    retried, retry_changed = store.prepare_project_move(
        "move-thread",
        move_id=move_id,
        source_project_id="project_" + "1" * 32,
        target_project_id="project_" + "2" * 32,
    )

    assert changed is True
    assert retry_changed is False
    assert moved["objective"] == created["objective"]
    assert moved["success_criteria"] == created["success_criteria"]
    assert moved["constraints"] == created["constraints"]
    assert moved["status"] == "paused"
    assert moved["continuation_status"] == "paused"
    assert moved["evidence"] == []
    assert moved["last_run_id"] is None
    assert moved["last_audit"] == {}
    assert moved["project_move_id"] == move_id
    assert retried["revision"] == moved["revision"]
    assert store.events(created["goal_id"])[-1]["event_type"] == "project_semantic_restart"


def test_running_goal_continuation_cannot_prepare_project_move(tmp_path):
    store = GoalStore(tmp_path / "goals.sqlite")
    store.create("running-goal", "正在续跑", initial_delay_seconds=0)
    claimed = store.claim_due_continuations(
        now=datetime.now(UTC) + timedelta(seconds=1),
    )
    assert claimed

    with pytest.raises(GoalTransitionError, match="Running Goal"):
        store.prepare_project_move(
            "running-goal",
            move_id="project_move_" + "b" * 32,
            source_project_id=None,
            target_project_id="project_" + "2" * 32,
        )


def test_goal_requires_evidence_and_three_repeated_blockers(tmp_path):
    store = GoalStore(tmp_path / "goals.sqlite")
    store.create("thread-1", "完成目标")

    with pytest.raises(GoalTransitionError, match="requires evidence"):
        store.complete("thread-1", evidence=[])

    first = store.observe_blocked("thread-1", reason="需要凭证", run_id="run-1")
    second = store.observe_blocked("thread-1", reason="需要凭证", run_id="run-2")
    third = store.observe_blocked("thread-1", reason="需要凭证", run_id="run-3")

    assert first["status"] == "active"
    assert second["status"] == "active"
    assert third["status"] == "blocked"
    assert third["block_streak"] == 3
    resumed = store.resume("thread-1")
    assert resumed["status"] == "active"
    assert resumed["block_streak"] == 0
    assert resumed["block_epoch"] == 1


def test_different_blocker_or_successful_run_resets_block_streak(tmp_path):
    store = GoalStore(tmp_path / "goals.sqlite")
    store.create("thread-1", "完成目标")
    store.observe_blocked("thread-1", reason="缺少 A", run_id="run-1")
    changed = store.observe_blocked("thread-1", reason="缺少 B", run_id="run-2")
    assert changed["block_streak"] == 1

    store.record_run("thread-1", run_id="run-3", status="success")
    after_progress = store.observe_blocked(
        "thread-1", reason="缺少 B", run_id="run-4"
    )
    assert after_progress["block_streak"] == 1


def test_only_one_unfinished_goal_is_allowed_per_thread(tmp_path):
    store = GoalStore(tmp_path / "goals.sqlite")
    store.create("thread-1", "第一个目标")

    with pytest.raises(GoalTransitionError, match="unfinished goal"):
        store.create("thread-1", "第二个目标")

    store.clear("thread-1")
    replacement = store.create("thread-1", "第二个目标")
    assert replacement["status"] == "active"


def test_goal_content_is_erased_with_thread_but_audit_shape_remains(tmp_path):
    store = GoalStore(tmp_path / "goals.sqlite")
    created = store.create("thread-1", "敏感目标", constraints=["敏感约束"])
    assert store.erase_thread("thread-1") is True

    erased = store.current("thread-1")
    events = store.events(created["goal_id"])

    assert erased["objective"] == "[deleted]"
    assert erased["success_criteria"] == []
    assert erased["constraints"] == []
    assert erased["status"] == "cleared"
    assert all(event["payload"] == {} for event in events)


def test_goal_continuation_claim_is_atomic_and_stale_worker_cannot_release(tmp_path):
    store = GoalStore(tmp_path / "goals.sqlite")
    created = store.create("thread-1", "完成目标", initial_delay_seconds=0)
    now = datetime.now(UTC) + timedelta(seconds=1)

    first = store.claim_due_continuations(now=now)
    second = store.claim_due_continuations(now=now)

    assert len(first) == 1
    assert second == []
    assert first[0]["continuation_status"] == "running"
    assert store.defer_continuation(
        created["goal_id"], "stale-run", delay_seconds=1, reason="stale"
    ) is False
    stale_audit = store.record_audit(
        "thread-1",
        run_id="stale-run",
        decision="complete",
        reason="stale completion",
        progress_sha256="stale",
        evidence=[{"kind": "test", "passed": True}],
        criterion_evidence={"0": [0]},
    )
    assert stale_audit["status"] == "active"
    assert stale_audit["continuation_run_id"] == first[0]["continuation_run_id"]
    assert store.defer_continuation(
        created["goal_id"],
        first[0]["continuation_run_id"],
        delay_seconds=1,
        reason="busy",
    ) is True


def test_goal_continuation_recovers_process_interruption(tmp_path):
    path = tmp_path / "goals.sqlite"
    store = GoalStore(path)
    store.create("thread-1", "完成目标", initial_delay_seconds=0)
    claimed = store.claim_due_continuations(
        now=datetime.now(UTC) + timedelta(seconds=1)
    )[0]
    store.close()

    reopened = GoalStore(path)
    assert reopened.recover_continuations() == 1
    recovered = reopened.unfinished("thread-1")
    assert recovered["continuation_status"] == "queued"
    assert recovered["continuation_run_id"] is None
    assert any(
        event["event_type"] == "continuation_recovered"
        for event in reopened.events(claimed["goal_id"])
    )


def test_goal_audit_completes_with_evidence_and_blocks_repeated_no_progress(tmp_path):
    store = GoalStore(tmp_path / "goals.sqlite")
    store.create("complete", "完成目标", initial_delay_seconds=0)
    completed = store.record_audit(
        "complete",
        run_id="run-complete",
        decision="complete",
        reason="全部标准有证据",
        progress_sha256="progress-a",
        evidence=[{"kind": "test", "passed": True}],
        criterion_evidence={"0": [0]},
    )
    assert completed["status"] == "complete"
    assert completed["continuation_status"] == "complete"

    store.create("stalled", "完成目标", initial_delay_seconds=0)
    statuses = []
    for index in range(3):
        goal = store.record_audit(
            "stalled",
            run_id=f"run-{index}",
            decision="continue",
            reason="仍需推进",
            progress_sha256="same-progress",
            evidence=[],
        )
        statuses.append(goal["status"])
    assert statuses == ["active", "active", "blocked"]
    assert goal["terminal_reason"] == "连续三轮没有新的可验证进展"

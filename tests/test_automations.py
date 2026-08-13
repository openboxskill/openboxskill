import asyncio
import sqlite3
from datetime import UTC, datetime, timedelta

import pytest

from core.automations import (
    AutomationBusyError,
    AutomationScheduler,
    AutomationStore,
    AutomationThreadBusy,
    next_occurrence,
)


def test_schedule_calculation_supports_interval_daily_and_weekly():
    start = datetime(2026, 8, 11, 1, 0, tzinfo=UTC)

    assert next_occurrence(
        {"kind": "interval", "every": 2, "unit": "hours"},
        "Asia/Shanghai",
        after=start,
    ) == start + timedelta(hours=2)
    assert next_occurrence(
        {"kind": "daily", "time": "10:30"},
        "Asia/Shanghai",
        after=start,
    ) == datetime(2026, 8, 11, 2, 30, tzinfo=UTC)
    assert next_occurrence(
        {"kind": "weekly", "weekdays": [2], "time": "09:00"},
        "Asia/Shanghai",
        after=start,
    ) == datetime(2026, 8, 12, 1, 0, tzinfo=UTC)


def test_next_wake_at_tracks_earliest_active_schedule(tmp_path):
    now = datetime(2026, 8, 11, 1, 0, tzinfo=UTC)
    store = AutomationStore(tmp_path / "automations.sqlite")
    later = store.create(
        name="later", prompt="later", thread_id="later",
        schedule={"kind": "once", "at": (now + timedelta(hours=2)).isoformat()},
        timezone="UTC", now=now,
    )
    earlier = store.create(
        name="earlier", prompt="earlier", thread_id="earlier",
        schedule={"kind": "once", "at": (now + timedelta(hours=1)).isoformat()},
        timezone="UTC", now=now,
    )

    assert store.next_wake_at() == now + timedelta(hours=1)
    store.set_enabled(earlier["automation_id"], False)
    assert store.next_wake_at() == now + timedelta(hours=2)
    store.set_enabled(later["automation_id"], False)
    assert store.next_wake_at() is None


def test_scheduler_wake_refresh_failure_does_not_change_successful_run(tmp_path):
    now = datetime(2026, 8, 11, 1, 0, tzinfo=UTC)
    store = AutomationStore(tmp_path / "automations.sqlite")
    automation = store.create(
        name="wake failure", prompt="still runs", thread_id="wake-failure",
        schedule={"kind": "once", "at": (now + timedelta(minutes=1)).isoformat()},
        timezone="UTC", now=now,
    )

    async def execute(_automation, _execution_id):
        return {"output": {"result": "done"}}

    def fail_refresh(_next_wake_at):
        raise RuntimeError("Task Scheduler unavailable")

    scheduler = AutomationScheduler(store, execute, schedule_changed=fail_refresh)
    count = asyncio.run(scheduler.run_due(now=now + timedelta(minutes=1)))

    assert count == 1
    assert store.runs(automation["automation_id"])[0]["status"] == "succeeded"


def test_automation_store_migrates_project_move_columns(tmp_path):
    path = tmp_path / "automations.sqlite"
    store = AutomationStore(path)
    store.close()
    move_columns = (
        "project_move_id",
        "project_move_source_project_id",
        "project_move_target_project_id",
        "project_move_previous_status",
        "project_move_prepared_at",
        "project_move_finalized_at",
    )
    with sqlite3.connect(path) as connection:
        for column in move_columns:
            connection.execute(f"ALTER TABLE automations DROP COLUMN {column}")

    reopened = AutomationStore(path)
    with sqlite3.connect(path) as connection:
        columns = {
            row[1] for row in connection.execute("PRAGMA table_info(automations)")
        }

    assert set(move_columns) <= columns
    reopened.close()


def test_automation_store_migrates_missed_window_state_with_safe_defaults(tmp_path):
    path = tmp_path / "automations.sqlite"
    store = AutomationStore(path)
    store.close()
    automation_columns = (
        "missed_run_policy", "missed_grace_seconds", "max_catch_up_runs",
        "catch_up_batch_id", "catch_up_remaining", "catch_up_future_at",
    )
    run_columns = (
        "missed_policy", "missed_count", "missed_from", "missed_to",
        "missed_batch_id",
    )
    with sqlite3.connect(path) as connection:
        for column in automation_columns:
            connection.execute(f"ALTER TABLE automations DROP COLUMN {column}")
        for column in run_columns:
            connection.execute(f"ALTER TABLE automation_runs DROP COLUMN {column}")

    reopened = AutomationStore(path)
    with sqlite3.connect(path) as connection:
        migrated_automation = {
            row[1] for row in connection.execute("PRAGMA table_info(automations)")
        }
        migrated_runs = {
            row[1] for row in connection.execute("PRAGMA table_info(automation_runs)")
        }

    assert set(automation_columns) <= migrated_automation
    assert set(run_columns) <= migrated_runs
    reopened.close()


def test_automation_store_migrates_archive_receipts_with_safe_defaults(tmp_path):
    path = tmp_path / "automations.sqlite"
    store = AutomationStore(path)
    store.close()
    with sqlite3.connect(path) as connection:
        connection.execute("ALTER TABLE automations DROP COLUMN archive_on_success")
        connection.execute("ALTER TABLE automations DROP COLUMN pending_trigger_kind")
        connection.execute("ALTER TABLE automation_runs DROP COLUMN trigger_kind")
        connection.execute("ALTER TABLE automation_runs DROP COLUMN archive_status")
        connection.execute("ALTER TABLE automation_runs DROP COLUMN archive_error")

    reopened = AutomationStore(path)
    with sqlite3.connect(path) as connection:
        automation_columns = {
            row[1] for row in connection.execute("PRAGMA table_info(automations)")
        }
        run_columns = {
            row[1] for row in connection.execute("PRAGMA table_info(automation_runs)")
        }

    assert {"archive_on_success", "pending_trigger_kind"} <= automation_columns
    assert {"trigger_kind", "archive_status", "archive_error"} <= run_columns
    reopened.close()


def test_only_final_scheduled_success_requests_archive(tmp_path):
    now = datetime(2026, 8, 11, 1, 0, tzinfo=UTC)
    store = AutomationStore(tmp_path / "automations.sqlite")
    once = store.create(
        name="一次归档", prompt="完成", thread_id="archive-once",
        schedule={"kind": "once", "at": (now + timedelta(minutes=1)).isoformat()},
        timezone="UTC", archive_on_success=True, now=now,
    )
    scheduled = store.claim_due(now=now + timedelta(minutes=1))[0]
    finished = store.finish_run(scheduled["run_id"], success=True, now=now + timedelta(minutes=2))
    receipt = store.run(scheduled["run_id"])

    recurring = store.create(
        name="循环不归档", prompt="完成", thread_id="archive-recurring",
        schedule={"kind": "interval", "every": 1, "unit": "hours"},
        timezone="UTC", archive_on_success=True, now=now,
    )
    recurring_run = store.claim_due(now=now + timedelta(hours=1))[0]
    store.finish_run(recurring_run["run_id"], success=True, now=now + timedelta(hours=1))

    assert finished["archive_requested"] is True
    assert receipt["trigger_kind"] == "scheduled"
    assert receipt["archive_status"] == "pending"
    assert store.run(recurring_run["run_id"])["archive_status"] == "not_requested"
    assert store.get(once["automation_id"])["status"] == "completed"
    assert store.get(recurring["automation_id"])["status"] == "active"


def test_manual_success_never_requests_archive_and_claim_is_scoped(tmp_path):
    now = datetime(2026, 8, 11, 1, 0, tzinfo=UTC)
    store = AutomationStore(tmp_path / "automations.sqlite")
    first = store.create(
        name="手动", prompt="完成", thread_id="manual",
        schedule={"kind": "once", "at": (now + timedelta(days=1)).isoformat()},
        timezone="UTC", archive_on_success=True, now=now,
    )
    other = store.create(
        name="同时到期", prompt="完成", thread_id="other",
        schedule={"kind": "once", "at": (now + timedelta(minutes=1)).isoformat()},
        timezone="UTC", now=now,
    )
    store.trigger_now(first["automation_id"], now=now)
    claimed = store.claim_due(now=now + timedelta(minutes=1), automation_id=first["automation_id"])
    assert len(claimed) == 1
    assert claimed[0]["automation"]["automation_id"] == first["automation_id"]
    assert store.get(other["automation_id"])["next_run_at"] is not None
    finished = store.finish_run(claimed[0]["run_id"], success=True, now=now + timedelta(minutes=2))
    assert finished["archive_requested"] is False
    assert store.run(claimed[0]["run_id"])["trigger_kind"] == "manual"


def test_archive_receipt_recovers_processing_state_after_restart(tmp_path):
    now = datetime(2026, 8, 11, 1, 0, tzinfo=UTC)
    path = tmp_path / "automations.sqlite"
    store = AutomationStore(path)
    store.create(
        name="恢复归档", prompt="完成", thread_id="recover-archive",
        schedule={"kind": "once", "at": (now + timedelta(minutes=1)).isoformat()},
        timezone="UTC", archive_on_success=True, now=now,
    )
    run = store.claim_due(now=now + timedelta(minutes=1))[0]
    store.finish_run(run["run_id"], success=True, now=now + timedelta(minutes=2))
    assert store.claim_pending_archives()[0]["run_id"] == run["run_id"]
    store.close()

    reopened = AutomationStore(path)
    assert reopened.recover_interrupted(now=now + timedelta(minutes=3)) == 0
    recovered = reopened.claim_pending_archives()
    assert [item["run_id"] for item in recovered] == [run["run_id"]]
    reopened.finish_archive(run["run_id"], success=True)
    assert reopened.run(run["run_id"])["archive_status"] == "succeeded"


def test_failed_attempt_does_not_archive_but_final_retry_success_does(tmp_path):
    now = datetime(2026, 8, 11, 1, 0, tzinfo=UTC)
    store = AutomationStore(
        tmp_path / "automations.sqlite", retry_delay_seconds=10
    )
    store.create(
        name="重试后归档", prompt="完成", thread_id="retry-archive",
        schedule={"kind": "once", "at": (now + timedelta(minutes=1)).isoformat()},
        timezone="UTC", archive_on_success=True, max_retries=1, now=now,
    )
    first = store.claim_due(now=now + timedelta(minutes=1))[0]
    failed = store.finish_run(
        first["run_id"], success=False, error="temporary",
        now=now + timedelta(minutes=1, seconds=1),
    )
    retry = store.claim_due(now=now + timedelta(minutes=1, seconds=11))[0]
    succeeded = store.finish_run(
        retry["run_id"], success=True,
        now=now + timedelta(minutes=1, seconds=12),
    )

    assert failed["will_retry"] is True
    assert failed["archive_requested"] is False
    assert store.run(first["run_id"])["archive_status"] == "not_requested"
    assert retry["execution_id"] == first["execution_id"]
    assert succeeded["archive_requested"] is True
    assert store.run(retry["run_id"])["archive_status"] == "pending"


def test_automation_claim_retry_success_and_notification_are_durable(tmp_path):
    now = datetime(2026, 8, 11, 1, 0, tzinfo=UTC)
    path = tmp_path / "automations.sqlite"
    store = AutomationStore(path, retry_delay_seconds=10)
    automation = store.create(
        name="日报",
        prompt="生成日报",
        thread_id="daily-thread",
        schedule={"kind": "interval", "every": 1, "unit": "hours"},
        timezone="Asia/Shanghai",
        now=now,
    )

    first = store.claim_due(now=now + timedelta(hours=1))[0]
    failed = store.finish_run(
        first["run_id"], success=False, error="temporary", now=now + timedelta(hours=1)
    )
    assert failed["will_retry"] is True
    assert store.notifications() == []

    retry = store.claim_due(now=now + timedelta(hours=1, seconds=10))[0]
    assert retry["execution_id"] == first["execution_id"]
    succeeded = store.finish_run(
        retry["run_id"], success=True, output_summary="日报完成",
        now=now + timedelta(hours=1, seconds=11),
    )
    assert succeeded["automation"]["next_run_at"] == (
        now + timedelta(hours=2)
    ).isoformat()
    notification = store.notifications(unread_only=True)[0]
    assert notification["automation_id"] == automation["automation_id"]
    assert notification["level"] == "success"
    store.close()

    reopened = AutomationStore(path)
    assert len(reopened.runs(automation["automation_id"])) == 2
    assert reopened.notifications()[0]["body"] == "日报完成"


def test_automation_project_move_pauses_retargets_finalizes_and_retries(tmp_path):
    store = AutomationStore(tmp_path / "automations.sqlite")
    automation = store.create(
        name="跨项目日报",
        prompt="生成日报",
        thread_id="move-thread",
        schedule={"kind": "interval", "every": 1, "unit": "hours"},
        timezone="Asia/Shanghai",
        project_context={"project_id": "project_" + "1" * 32},
    )
    target = {"project_id": "project_" + "2" * 32, "relative_path": "."}
    move_id = "project_move_" + "c" * 32

    prepared, changed = store.prepare_project_move(
        automation["automation_id"],
        move_id=move_id,
        source_project_id="project_" + "1" * 32,
        target_project_id="project_" + "2" * 32,
        project_context=target,
    )
    finalized = store.finalize_project_move(move_id)[0]
    retried, retry_changed = store.prepare_project_move(
        automation["automation_id"],
        move_id=move_id,
        source_project_id="project_" + "1" * 32,
        target_project_id="project_" + "2" * 32,
        project_context=target,
    )

    assert changed is True
    assert prepared["status"] == "paused"
    assert prepared["project_context"] == target
    assert prepared["project_move_previous_status"] == "active"
    assert finalized["status"] == "active"
    assert finalized["project_move_finalized_at"]
    assert retry_changed is False
    assert retried["status"] == "active"


def test_running_automation_cannot_prepare_project_move(tmp_path):
    now = datetime.now(UTC)
    store = AutomationStore(tmp_path / "automations.sqlite")
    automation = store.create(
        name="运行中的任务",
        prompt="执行",
        thread_id="move-thread",
        schedule={"kind": "interval", "every": 1, "unit": "hours"},
        timezone="Asia/Shanghai",
        now=now,
    )
    assert store.claim_due(now=now + timedelta(hours=1))

    with pytest.raises(AutomationBusyError, match="Running automation"):
        store.prepare_project_move(
            automation["automation_id"],
            move_id="project_move_" + "d" * 32,
            source_project_id=None,
            target_project_id=None,
            project_context={},
        )


def test_scheduler_executes_claimed_task_once(tmp_path):
    now = datetime(2026, 8, 11, 1, 0, tzinfo=UTC)
    store = AutomationStore(tmp_path / "automations.sqlite")
    store.create(
        name="检查",
        prompt="检查项目",
        thread_id="check-thread",
        schedule={"kind": "once", "at": (now + timedelta(minutes=1)).isoformat()},
        timezone="UTC",
        now=now,
    )
    calls = []

    async def execute(automation, run_id):
        calls.append((automation["thread_id"], run_id))
        return {"output": {"result": "检查完成"}}

    scheduler = AutomationScheduler(store, execute)
    count = asyncio.run(scheduler.run_due(now=now + timedelta(minutes=1)))

    assert count == 1
    assert len(calls) == 1
    assert store.list()[0]["status"] == "completed"
    assert store.notifications()[0]["body"] == "检查完成"


def test_busy_thread_defers_without_retry_budget_or_failure_notification(tmp_path):
    now = datetime(2026, 8, 11, 1, 0, tzinfo=UTC)
    store = AutomationStore(tmp_path / "automations.sqlite")
    automation = store.create(
        name="串行检查",
        prompt="检查项目",
        thread_id="busy-thread",
        schedule={"kind": "once", "at": (now + timedelta(minutes=1)).isoformat()},
        timezone="UTC",
        now=now,
    )

    async def busy(_automation, _execution_id):
        raise AutomationThreadBusy("thread_busy")

    scheduler = AutomationScheduler(store, busy)
    assert asyncio.run(scheduler.run_due(now=now + timedelta(minutes=1))) == 1

    deferred = store.runs(automation["automation_id"])[0]
    current = store.get(automation["automation_id"])
    assert deferred["status"] == "deferred"
    assert deferred["error"] == "thread_busy"
    assert current["retry_count"] == 0
    assert current["pending_execution_id"] == deferred["execution_id"]
    assert store.notifications() == []

    claimed = store.claim_due(
        now=datetime.fromisoformat(current["next_run_at"]) + timedelta(seconds=1)
    )[0]
    assert claimed["execution_id"] == deferred["execution_id"]
    assert claimed["attempt"] == 1


def test_automations_can_be_looked_up_by_target_thread(tmp_path):
    now = datetime(2026, 8, 11, 1, 0, tzinfo=UTC)
    store = AutomationStore(tmp_path / "automations.sqlite")
    created = store.create(
        name="linked",
        prompt="linked prompt",
        thread_id="linked-thread",
        schedule={"kind": "daily", "time": "09:00"},
        timezone="UTC",
        now=now,
    )
    store.create(
        name="other",
        prompt="other prompt",
        thread_id="other-thread",
        schedule={"kind": "daily", "time": "09:00"},
        timezone="UTC",
        now=now,
    )

    assert [item["automation_id"] for item in store.for_thread("linked-thread")] == [
        created["automation_id"]
    ]


def test_automation_definition_can_be_edited_and_rescheduled(tmp_path):
    now = datetime(2026, 8, 11, 1, 0, tzinfo=UTC)
    store = AutomationStore(tmp_path / "automations.sqlite")
    created = store.create(
        name="旧名称",
        prompt="旧提示",
        thread_id="edit-thread",
        schedule={"kind": "daily", "time": "09:00"},
        timezone="Asia/Shanghai",
        now=now,
    )

    updated = store.update(
        created["automation_id"],
        name="新名称",
        prompt="新提示",
        schedule={"kind": "daily", "time": "11:00"},
        now=now,
    )

    assert updated["name"] == "新名称"
    assert updated["prompt"] == "新提示"
    assert updated["next_run_at"] == datetime(2026, 8, 11, 3, 0, tzinfo=UTC).isoformat()


def test_missed_interval_coalesces_to_newest_due_occurrence(tmp_path):
    now = datetime(2026, 8, 11, 0, 0, tzinfo=UTC)
    store = AutomationStore(tmp_path / "automations.sqlite")
    automation = store.create(
        name="合并补跑", prompt="检查", thread_id="coalesce",
        schedule={"kind": "interval", "every": 1, "unit": "hours"},
        timezone="UTC", missed_run_policy="coalesce",
        missed_grace_seconds=300, now=now,
    )

    claimed = store.claim_due(now=now + timedelta(hours=5, minutes=10))[0]
    run = store.run(claimed["run_id"])
    finished = store.finish_run(
        claimed["run_id"], success=True, now=now + timedelta(hours=5, minutes=11)
    )

    assert run["scheduled_for"] == (now + timedelta(hours=5)).isoformat()
    assert run["missed_policy"] == "coalesce"
    assert run["missed_count"] == 4
    assert run["missed_from"] == (now + timedelta(hours=1)).isoformat()
    assert run["missed_to"] == (now + timedelta(hours=5)).isoformat()
    assert finished["automation"]["next_run_at"] == (
        now + timedelta(hours=6)
    ).isoformat()
    assert store.get(automation["automation_id"])["catch_up_remaining"] == 0


def test_missed_interval_skip_records_receipt_without_execution_or_notification(tmp_path):
    now = datetime(2026, 8, 11, 0, 0, tzinfo=UTC)
    store = AutomationStore(tmp_path / "automations.sqlite")
    automation = store.create(
        name="过期跳过", prompt="检查", thread_id="skip",
        schedule={"kind": "interval", "every": 1, "unit": "hours"},
        timezone="UTC", missed_run_policy="skip", now=now,
    )

    assert store.claim_due(now=now + timedelta(hours=4, minutes=10)) == []
    run = store.runs(automation["automation_id"])[0]
    current = store.get(automation["automation_id"])

    assert run["status"] == "skipped"
    assert run["attempt"] == 0
    assert run["missed_policy"] == "skip"
    assert run["missed_count"] == 4
    assert current["next_run_at"] == (now + timedelta(hours=5)).isoformat()
    assert current["retry_count"] == 0
    assert store.notifications() == []


def test_missed_interval_catch_up_is_sequential_and_bounded(tmp_path):
    now = datetime(2026, 8, 11, 0, 0, tzinfo=UTC)
    store = AutomationStore(tmp_path / "automations.sqlite")
    automation = store.create(
        name="有限补跑", prompt="检查", thread_id="catch-up",
        schedule={"kind": "interval", "every": 1, "unit": "hours"},
        timezone="UTC", missed_run_policy="catch_up", max_catch_up_runs=3,
        now=now,
    )
    wake = now + timedelta(hours=5, minutes=10)
    claimed_runs = []
    for offset in range(3):
        claimed = store.claim_due(now=wake + timedelta(seconds=offset))[0]
        claimed_runs.append(store.run(claimed["run_id"]))
        store.finish_run(
            claimed["run_id"], success=True,
            now=wake + timedelta(seconds=offset, milliseconds=500),
        )

    assert [run["scheduled_for"] for run in claimed_runs] == [
        (now + timedelta(hours=value)).isoformat() for value in (1, 2, 3)
    ]
    assert claimed_runs[0]["missed_count"] == 2
    assert len({run["missed_batch_id"] for run in claimed_runs}) == 1
    current = store.get(automation["automation_id"])
    assert current["next_run_at"] == (now + timedelta(hours=6)).isoformat()
    assert current["catch_up_batch_id"] is None
    assert current["catch_up_remaining"] == 0
    assert store.claim_due(now=wake + timedelta(seconds=4)) == []


def test_catch_up_batch_survives_failure_retry_and_process_restart(tmp_path):
    now = datetime(2026, 8, 11, 0, 0, tzinfo=UTC)
    path = tmp_path / "automations.sqlite"
    store = AutomationStore(path, retry_delay_seconds=10)
    automation = store.create(
        name="恢复补跑", prompt="检查", thread_id="recover-catch-up",
        schedule={"kind": "interval", "every": 1, "unit": "hours"},
        timezone="UTC", missed_run_policy="catch_up", max_catch_up_runs=2,
        max_retries=1, now=now,
    )
    wake = now + timedelta(hours=4, minutes=10)
    first = store.claim_due(now=wake)[0]
    batch_id = store.run(first["run_id"])["missed_batch_id"]
    store.close()

    reopened = AutomationStore(path, retry_delay_seconds=10)
    assert reopened.recover_interrupted(now=wake + timedelta(seconds=1)) == 1
    retry = reopened.claim_due(now=wake + timedelta(seconds=11))[0]
    retry_run = reopened.run(retry["run_id"])
    assert retry["execution_id"] == first["execution_id"]
    assert retry_run["attempt"] == 2
    reopened.finish_run(
        retry["run_id"], success=True, now=wake + timedelta(seconds=12)
    )
    second = reopened.claim_due(now=wake + timedelta(seconds=13))[0]
    second_run = reopened.run(second["run_id"])

    assert second_run["scheduled_for"] == (now + timedelta(hours=2)).isoformat()
    assert second_run["missed_batch_id"] == batch_id
    reopened.finish_run(
        second["run_id"], success=True, now=wake + timedelta(seconds=14)
    )
    current = reopened.get(automation["automation_id"])
    assert current["next_run_at"] == (now + timedelta(hours=5)).isoformat()
    assert current["catch_up_remaining"] == 0


def test_polling_inside_grace_is_not_labeled_as_missed(tmp_path):
    now = datetime(2026, 8, 11, 0, 0, tzinfo=UTC)
    store = AutomationStore(tmp_path / "automations.sqlite")
    store.create(
        name="正常轮询", prompt="检查", thread_id="grace",
        schedule={"kind": "interval", "every": 1, "unit": "hours"},
        timezone="UTC", missed_run_policy="skip", missed_grace_seconds=300,
        now=now,
    )

    claimed = store.claim_due(now=now + timedelta(hours=1, seconds=30))[0]
    run = store.run(claimed["run_id"])

    assert run["missed_policy"] is None
    assert run["missed_count"] == 0


def test_scheduler_drains_bounded_catch_up_batch_in_one_wake(tmp_path):
    now = datetime.now(UTC).replace(microsecond=0) - timedelta(hours=6)
    store = AutomationStore(tmp_path / "automations.sqlite")
    automation = store.create(
        name="一次唤醒补完", prompt="检查", thread_id="drain-catch-up",
        schedule={"kind": "interval", "every": 1, "unit": "hours"},
        timezone="UTC", missed_run_policy="catch_up", max_catch_up_runs=3,
        missed_grace_seconds=0, now=now,
    )
    calls = []

    async def execute(_automation, execution_id):
        calls.append(execution_id)
        return {"output": {"result": "完成"}}

    scheduler = AutomationScheduler(store, execute)
    count = asyncio.run(scheduler.run_due(now=now + timedelta(hours=5, minutes=10)))
    runs = list(reversed(store.runs(automation["automation_id"])))

    assert count == 3
    assert len(calls) == 3
    assert [run["scheduled_for"] for run in runs] == [
        (now + timedelta(hours=value)).isoformat() for value in (1, 2, 3)
    ]
    assert store.get(automation["automation_id"])["catch_up_remaining"] == 0

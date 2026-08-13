"""Goal continuation cadence, quiet hours, round limits, and wake coordination."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

from config.settings import Settings
from context.message_queue import MessageQueue
from core.automation_wake import earliest_wake_at
from core.goals import GoalStore
from web.runtime import RunRegistry, RuntimeContainer


def _gap_seconds(iso_value: str, since: datetime) -> float:
    return (datetime.fromisoformat(iso_value) - since).total_seconds()


def test_quiet_hours_cross_midnight_defers_to_window_end():
    # Quiet hours are evaluated in the system local timezone; 23:30 local
    # inside a 23:00-07:00 window must land on 07:00 the next local day.
    quiet = {"start": "23:00", "end": "07:00"}
    local_tz = datetime.now().astimezone().tzinfo
    base_local = datetime(2026, 3, 8, 23, 30, tzinfo=local_tz)
    result = GoalStore._apply_quiet_hours(base_local.astimezone(UTC), quiet)
    result_local = result.astimezone()
    assert (result_local.hour, result_local.minute) == (7, 0)
    assert result_local.date() == (base_local + timedelta(days=1)).date()


def test_quiet_hours_same_day_window_and_outside_window():
    same_day = {"start": "01:00", "end": "02:00"}
    local_tz = datetime.now().astimezone().tzinfo
    inside = datetime(2026, 6, 1, 1, 30, tzinfo=local_tz)
    deferred = GoalStore._apply_quiet_hours(inside.astimezone(UTC), same_day)
    deferred_local = deferred.astimezone()
    assert (deferred_local.hour, deferred_local.minute) == (2, 0)
    assert deferred_local.date() == inside.date()

    outside = datetime(2026, 6, 1, 12, 0, tzinfo=local_tz)
    unchanged = GoalStore._apply_quiet_hours(
        outside.astimezone(UTC), {"start": "23:00", "end": "07:00"}
    )
    assert unchanged == outside.astimezone(UTC)


def test_create_inside_quiet_window_defers_first_continuation(tmp_path):
    store = GoalStore(tmp_path / "goals.sqlite")
    local_now = datetime.now().astimezone()
    start = (local_now - timedelta(minutes=2)).strftime("%H:%M")
    end = (local_now + timedelta(hours=1)).strftime("%H:%M")
    goal = store.create(
        "thread",
        "durable objective",
        initial_delay_seconds=0,
        quiet_hours={"start": start, "end": end},
    )
    next_local = datetime.fromisoformat(goal["next_continue_at"]).astimezone()
    boundary = local_now.replace(
        hour=int(end[:2]), minute=int(end[3:]), second=0, microsecond=0
    )
    if boundary <= local_now:
        boundary += timedelta(days=1)
    assert abs((next_local - boundary).total_seconds()) < 2


def test_interval_change_during_running_round_applies_next_round(tmp_path):
    store = GoalStore(tmp_path / "goals.sqlite")
    created = store.create("thread", "durable objective", initial_delay_seconds=0)
    claimed = store.claim_due_continuations()
    assert len(claimed) == 1
    run_id = claimed[0]["continuation_run_id"]

    updated = store.set_cadence("thread", continuation_interval_seconds=120.0)
    assert updated["revision"] == created["revision"] + 1
    # The running round is not interrupted.
    assert updated["continuation_status"] == "running"
    assert updated["continuation_run_id"] == run_id

    before = datetime.now(UTC)
    result = store.record_audit(
        "thread",
        run_id=run_id,
        decision="continue",
        reason="more work",
        progress_sha256="p1",
        evidence=[],
        continuation_delay_seconds=1.0,
    )
    gap = _gap_seconds(result["next_continue_at"], before)
    assert 100.0 < gap <= 121.0


def test_max_consecutive_rounds_blocks_goal(tmp_path):
    store = GoalStore(tmp_path / "goals.sqlite")
    store.create(
        "thread", "durable objective", initial_delay_seconds=0,
        max_consecutive_rounds=1,
    )
    claimed = store.claim_due_continuations()
    result = store.record_audit(
        "thread",
        run_id=claimed[0]["continuation_run_id"],
        decision="continue",
        reason="still working",
        progress_sha256="p1",
        evidence=[],
    )
    assert result["status"] == "blocked"
    assert result["continuation_status"] == "blocked"
    assert result["next_continue_at"] is None
    assert "上限" in result["terminal_reason"]
    events = [event["event_type"] for event in store.events(result["goal_id"])]
    assert "round_limit_blocked" in events


def test_max_daily_rounds_defers_to_next_local_day(tmp_path):
    store = GoalStore(tmp_path / "goals.sqlite")
    store.create(
        "thread", "durable objective", initial_delay_seconds=0,
        max_daily_rounds=1,
    )
    claimed = store.claim_due_continuations()
    result = store.record_audit(
        "thread",
        run_id=claimed[0]["continuation_run_id"],
        decision="continue",
        reason="still working",
        progress_sha256="p1",
        evidence=[],
    )
    assert result["status"] == "active"
    assert result["continuation_status"] == "deferred"
    next_local = datetime.fromisoformat(result["next_continue_at"]).astimezone()
    today = datetime.now().astimezone().date()
    assert next_local.date() > today
    events = [event["event_type"] for event in store.events(result["goal_id"])]
    assert "daily_limit_deferred" in events
    # The next local day the goal becomes claimable again.
    reclaimed = store.claim_due_continuations(
        now=datetime.now(UTC) + timedelta(days=1, seconds=60)
    )
    assert len(reclaimed) == 1


def test_pause_condition_on_blocked_pauses_goal(tmp_path):
    store = GoalStore(tmp_path / "goals.sqlite")
    created = store.create(
        "thread", "durable objective", initial_delay_seconds=0,
        pause_conditions=["on_blocked"],
    )
    claimed = store.claim_due_continuations()
    result = store.record_audit(
        "thread",
        run_id=claimed[0]["continuation_run_id"],
        decision="blocked",
        reason="需要批准同一高危操作",
        progress_sha256="p1",
        evidence=[],
    )
    assert result["status"] == "paused"
    assert result["continuation_status"] == "paused"
    assert result["next_continue_at"] is None
    assert result["revision"] == created["revision"] + 1
    events = store.events(result["goal_id"])
    auto_paused = [e for e in events if e["event_type"] == "auto_paused"]
    assert auto_paused[0]["payload"]["condition"] == "on_blocked"


def test_pause_condition_on_error_pauses_goal_but_not_busy_defer(tmp_path):
    store = GoalStore(tmp_path / "goals.sqlite")
    store.create(
        "thread", "durable objective", initial_delay_seconds=0,
        pause_conditions=["on_error"],
    )
    claimed = store.claim_due_continuations()
    goal_id = claimed[0]["goal_id"]
    assert store.defer_continuation(
        goal_id, claimed[0]["continuation_run_id"],
        delay_seconds=5, reason="RuntimeError",
    ) is True
    paused = store.current("thread")
    assert paused["status"] == "paused"
    events = store.events(goal_id)
    auto_paused = [e for e in events if e["event_type"] == "auto_paused"]
    assert auto_paused[0]["payload"]["condition"] == "on_error"

    store.resume("thread")
    reclaimed = store.claim_due_continuations()
    assert store.defer_continuation(
        reclaimed[0]["goal_id"], reclaimed[0]["continuation_run_id"],
        delay_seconds=5, reason="thread_busy",
    ) is True
    busy = store.current("thread")
    assert busy["status"] == "active"
    assert busy["continuation_status"] == "deferred"


def test_identical_blocked_evidence_backs_off_then_stops(tmp_path):
    store = GoalStore(tmp_path / "goals.sqlite")
    store.create("thread", "durable objective", initial_delay_seconds=0)
    gaps: list[float] = []
    due_at = datetime.now(UTC)
    for round_index in range(2):
        claimed = store.claim_due_continuations(now=due_at)
        assert len(claimed) == 1
        before = datetime.now(UTC)
        result = store.record_audit(
            "thread",
            run_id=claimed[0]["continuation_run_id"],
            decision="blocked",
            reason="同一审批证据未变化",
            progress_sha256=f"p{round_index}",
            evidence=[],
            continuation_delay_seconds=10.0,
        )
        assert result["status"] == "active"
        gaps.append(_gap_seconds(result["next_continue_at"], before))
        due_at = datetime.fromisoformat(result["next_continue_at"]) + timedelta(
            seconds=1
        )
    # Backoff: the same blocked evidence must never shorten the next wake.
    assert gaps[0] > 15.0
    assert gaps[1] > gaps[0]
    claimed = store.claim_due_continuations(now=due_at)
    result = store.record_audit(
        "thread",
        run_id=claimed[0]["continuation_run_id"],
        decision="blocked",
        reason="同一审批证据未变化",
        progress_sha256="p3",
        evidence=[],
        continuation_delay_seconds=10.0,
    )
    assert result["status"] == "blocked"
    assert result["next_continue_at"] is None


def test_schedule_observer_notified_and_failure_isolated(tmp_path):
    store = GoalStore(tmp_path / "goals.sqlite")
    calls: list[int] = []
    store.set_schedule_observer(lambda: calls.append(1))
    store.create("thread", "durable objective")
    store.pause("thread")
    store.resume("thread")
    store.edit("thread", objective="durable objective v2")
    store.set_cadence("thread", max_daily_rounds=2)
    store.complete("thread", evidence=[{"kind": "result"}])
    assert len(calls) == 6

    def boom() -> None:
        raise RuntimeError("schtasks unavailable")

    store.set_schedule_observer(boom)
    failing = store.create("other", "second objective")
    paused = store.pause("other")
    # Observer failures never rewrite authoritative Goal state.
    assert failing["continuation_status"] == "queued"
    assert paused["status"] == "paused"
    assert paused["continuation_status"] == "paused"


def test_next_continuation_at_reflects_active_schedules(tmp_path):
    store = GoalStore(tmp_path / "goals.sqlite")
    late = store.create("late", "late objective", initial_delay_seconds=100)
    early = store.create("early", "early objective", initial_delay_seconds=5)
    assert store.next_continuation_at() == datetime.fromisoformat(
        early["next_continue_at"]
    )
    store.pause("early")
    assert store.next_continuation_at() == datetime.fromisoformat(
        late["next_continue_at"]
    )
    store.complete("late", evidence=[{"kind": "result"}])
    assert store.next_continuation_at() is None


def test_earliest_wake_at_prefers_goal_over_automation():
    automation_next = datetime.now(UTC) + timedelta(hours=1)
    goal_next = datetime.now(UTC) + timedelta(minutes=5)
    assert earliest_wake_at(automation_next, goal_next) == goal_next
    assert earliest_wake_at(goal_next, None) == goal_next
    assert earliest_wake_at(None, None) is None
    naive = datetime(2030, 1, 1)  # noqa: DTZ001 - intentionally naive input
    assert earliest_wake_at(None, naive).tzinfo is not None


class _FakeWake:
    def __init__(self) -> None:
        self.calls: list[datetime | None] = []
        self.fail = False

    def reconcile(self, next_wake_at: datetime | None) -> dict[str, object]:
        if self.fail:
            raise RuntimeError("schtasks unavailable")
        self.calls.append(next_wake_at)
        return {"enabled": True}


def _worker_settings(tmp_path):
    return Settings(
        _env_file=None,
        llm_provider="local",
        memory_backend="local",
        bigbox_memory_dir=tmp_path / "data",
        goal_continuation_enabled=False,
    )


def test_container_reconciles_combined_wake_and_isolates_failures(tmp_path):
    wake = _FakeWake()

    async def exercise():
        container = RuntimeContainer(
            _worker_settings(tmp_path),
            RunRegistry(),
            message_queue=MessageQueue(),
            automation_wake=wake,
        )
        await container.start(background_workers=False)
        try:
            store = container.runtime.goal_store
            goal = store.create("thread", "durable objective", initial_delay_seconds=60)
            # Goal schedule changes reach the OS wake coordinator.
            assert wake.calls[-1] == store.next_continuation_at()
            assert container.earliest_wake_at() == datetime.fromisoformat(
                goal["next_continue_at"]
            )

            earlier = datetime.now(UTC) + timedelta(seconds=10)
            container.automation_store.next_wake_at = lambda: earlier
            assert container.earliest_wake_at() == earlier

            # Refresh failure stays diagnostic and never rewrites Goal state.
            wake.fail = True
            before = store.current("thread")
            container.reconcile_wake()
            after = store.current("thread")
            assert after["continuation_status"] == before["continuation_status"]
            assert after["next_continue_at"] == before["next_continue_at"]

            # Completion recomputes the wake; with nothing left it is None.
            wake.fail = False
            store.complete("thread", evidence=[{"kind": "result"}])
            assert wake.calls[-1] == earlier  # only the Automation remains
            container.automation_store.next_wake_at = lambda: None
            store.create("second", "second objective", initial_delay_seconds=30)
            store.pause("second")
            assert wake.calls[-1] is None
        finally:
            await container.shutdown()

    asyncio.run(exercise())


def test_fresh_window_rebuilds_final_state_from_goal_events_journal(tmp_path):
    store = GoalStore(tmp_path / "goals.sqlite")
    goal = store.create("thread", "durable objective", initial_delay_seconds=0)
    claimed = store.claim_due_continuations()
    store.record_audit(
        "thread",
        run_id=claimed[0]["continuation_run_id"],
        decision="complete",
        reason="criteria met",
        progress_sha256="final",
        evidence=[{"kind": "result"}],
    )
    # A new window replays nothing from the sender's memory: the persisted
    # goal row plus the goal_events journal are the whole source of truth.
    rebuilt = store.current("thread")
    assert rebuilt["goal_id"] == goal["goal_id"]
    assert rebuilt["status"] == "complete"
    journal = store.events(goal["goal_id"])
    event_types = [event["event_type"] for event in journal]
    assert event_types[:2] == ["created", "continuation_claimed"]
    assert "completion_audited" in event_types
    assert event_types[-1] == "completed"

"""Static regression checks for multi-window Goal progress sync."""

from pathlib import Path

SCRIPT = (
    Path(__file__).parents[1] / "web" / "static" / "app.js"
).read_text(encoding="utf-8")


def test_goal_sync_kinds_extend_view_sync_channel():
    assert "const GOAL_SYNC_KINDS = new Set([" in SCRIPT
    for kind in (
        '"goal_run_started"',
        '"goal_criterion_progress"',
        '"goal_audit_decision"',
        '"goal_next_wake"',
        '"goal_paused"',
        '"goal_blocked"',
        '"goal_complete"',
    ):
        assert kind in SCRIPT


def test_goal_sync_events_carry_revision_and_sequence():
    assert "goal_id: goal.goal_id," in SCRIPT
    assert "revision: goal.revision || 0," in SCRIPT
    assert "sequence: goal.continuation_round || 0," in SCRIPT


def test_receiver_drops_out_of_order_goal_events():
    assert "function isStaleGoalSync(event)" in SCRIPT
    assert "goalSyncSequences.get(event.goal_id)" in SCRIPT
    assert "current[0] < seen[0]" in SCRIPT
    assert "current[1] <= seen[1]" in SCRIPT
    assert "if (isStaleGoalSync(event)) return;" in SCRIPT


def test_receiver_rebuilds_from_persisted_goal_state():
    # The sender window's memory is never trusted: receivers refetch the
    # durable goal row (backed by the goal_events journal server-side).
    assert "function receiveGoalSync(event)" in SCRIPT
    assert '`/api/threads/${encodeURIComponent(activeThreadId)}/goal`' in SCRIPT
    assert "renderGoal(await response.json());" in SCRIPT
    assert "GOAL_SYNC_KINDS.has(event.kind)" in SCRIPT


def test_goal_complete_reaches_hidden_windows_like_run_settled():
    # Hidden windows keep the throttled poll as the final-state fallback.
    assert "document.hidden ? 30_000 : 5_000" in SCRIPT
    assert 'publishViewChange("run_settled", runThreadId)' in SCRIPT
    assert 'kinds.push("goal_complete")' in SCRIPT
    assert "if (!activeRunId) await restoreThread(activeThreadId, true);" in SCRIPT


def test_render_goal_publishes_sync_signals():
    assert "function publishGoalSync(goal)" in SCRIPT
    assert "publishGoalSync(activeGoal);" in SCRIPT

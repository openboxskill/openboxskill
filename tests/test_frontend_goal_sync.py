"""Behavior-level regression tests for multi-window Goal progress sync."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).parents[1]
APP_SCRIPT = (ROOT / "web" / "static" / "app.js").read_text(encoding="utf-8")
SYNC_SCRIPT = ROOT / "web" / "static" / "goal-sync.js"


def _run_node(expression: str) -> dict:
    script = f"""
const sync = require({json.dumps(str(SYNC_SCRIPT))});
const result = (() => {{ {expression} }})();
process.stdout.write(JSON.stringify(result));
"""
    completed = subprocess.run(
        ["node", "-e", script],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=10,
    )
    return json.loads(completed.stdout)


def test_goal_sync_state_machine_emits_every_progress_kind():
    result = _run_node(
        """
const value = sync.signal({
  status: "complete",
  continuation_status: "running",
  continuation_round: 3,
  next_continue_at: "2026-08-13T12:00:00Z",
  last_audit: {decision: "continue", criterion_evidence: {tests: "passed"}},
});
return {value, kinds: sync.kinds(value)};
"""
    )
    assert result["value"]["criteria"] == '{"tests":"passed"}'
    assert set(result["kinds"]) == {
        "goal_complete",
        "goal_run_started",
        "goal_audit_decision",
        "goal_criterion_progress",
        "goal_next_wake",
    }


def test_sequence_tracker_rejects_duplicate_and_out_of_order_events():
    result = _run_node(
        """
const tracker = new sync.SequenceTracker();
const accept = (revision, sequence) => tracker.accept({
  goal_id: "goal-1", revision, sequence,
});
return [
  accept(1, 1),
  accept(1, 1),
  accept(1, 0),
  accept(1, 2),
  accept(2, 0),
  accept(1, 99),
  accept("3", "1"),
];
"""
    )
    assert result == [True, False, False, True, True, False, True]


def test_sequence_tracker_isolated_by_goal_and_allows_unscoped_events():
    result = _run_node(
        """
const tracker = new sync.SequenceTracker();
return [
  tracker.accept({goal_id: "a", revision: 4, sequence: 2}),
  tracker.accept({goal_id: "b", revision: 1, sequence: 0}),
  tracker.accept({goal_id: "a", revision: 4, sequence: 1}),
  tracker.accept({revision: 0, sequence: 0}),
];
"""
    )
    assert result == [True, True, False, True]


def test_page_uses_the_executed_state_machine_and_persisted_refetch():
    assert "new window.BigboxGoalSync.SequenceTracker()" in APP_SCRIPT
    assert "window.BigboxGoalSync.kinds(signal)" in APP_SCRIPT
    assert "return !goalSyncSequences.accept(event);" in APP_SCRIPT
    assert '`/api/threads/${encodeURIComponent(activeThreadId)}/goal`' in APP_SCRIPT
    assert "renderGoal(await response.json());" in APP_SCRIPT
    assert "document.hidden ? 30_000 : 5_000" in APP_SCRIPT


def test_goal_sync_scripts_are_loaded_in_dependency_order():
    page = (ROOT / "web" / "static" / "index.html").read_text(encoding="utf-8")
    assert page.index("/static/goal-sync.js") < page.index("/static/app.js")

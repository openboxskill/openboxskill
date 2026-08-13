from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_live_subagent_controls_are_bound_to_durable_api_and_progress_events():
    script = (ROOT / "web" / "static" / "app.js").read_text(encoding="utf-8")
    styles = (ROOT / "web" / "static" / "usage.css").read_text(encoding="utf-8")

    assert "function renderSubagentProgress" in script
    assert "function updateSubagentProgress" in script
    assert '`/api/subagents/${encodeURIComponent(subagentId)}`' in script
    assert '`/api/subagents/${encodeURIComponent(subagentId)}/messages`' in script
    assert '`/api/subagents/${encodeURIComponent(subagentId)}/spawn`' in script
    assert 'value.type === "subtask_spawned"' in script
    assert 'value.type === "subtask_recovered"' in script
    assert 'value.type === "subtask_paused"' in script
    assert 'value.type === "subtask_cancelled"' in script
    assert ".subagent-progress-actions" in styles

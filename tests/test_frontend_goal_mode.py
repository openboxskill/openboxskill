from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_goal_progress_row_and_controls_are_rendered():
    markup = (ROOT / "web" / "static" / "index.html").read_text(encoding="utf-8")
    styles = (ROOT / "web" / "static" / "styles.css").read_text(encoding="utf-8")

    assert 'id="goal-progress"' in markup
    assert 'id="goal-pause-resume"' in markup
    assert 'id="goal-edit"' in markup
    assert 'id="goal-clear"' in markup
    assert 'id="goal-handoff-export"' in markup
    assert 'id="goal-handoff-import"' in markup
    assert 'id="goal-handoff-input"' in markup
    assert 'id="goal-binding-dialog"' in markup
    assert 'id="goal-binding-candidates"' in markup
    assert ".goal-progress" in styles
    assert '.goal-progress[data-status="blocked"]' in styles


def test_goal_command_uses_persistent_api_and_first_prompt():
    script = (ROOT / "web" / "static" / "app.js").read_text(encoding="utf-8")

    assert 'message.startsWith("/goal ")' in script
    assert "startGoal(objective)" in script
    assert ".then(() => runCommand(objective))" in script
    assert 'method: "PATCH"' in script
    assert "renderGoal(finalState.goal)" in script
    assert 'activeGoal.continuation_status === "running"' in script
    assert "GOAL AUTO · 第" in script
    assert "!message.goal_continuation" in script


def test_goal_handoff_ui_uses_confirmed_file_export_and_import():
    script = (ROOT / "web" / "static" / "app.js").read_text(encoding="utf-8")

    assert "/goal/handoff" in script
    assert 'apiFetch("/api/goal-handoffs/import"' in script
    assert "JSON.stringify({confirmed: true})" in script
    assert "JSON.stringify({bundle, confirmed: true})" in script
    assert "downloadGoalHandoff(payload.bundle)" in script
    assert 'sessionStorage.setItem("bigbox-thread-id", threadId)' in script
    assert "await restoreThread(threadId, true)" in script
    assert "/api/projects/binding-candidates?portable_key=" in script
    assert 'apiFetch("/api/projects/bindings"' in script
    assert "await chooseGoalBindingCandidate(payload.items)" in script
    assert "source_project_id: reference.project_id" in script

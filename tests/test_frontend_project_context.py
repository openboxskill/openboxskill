"""Static regression checks for project context and stale-run cleanup."""

from pathlib import Path

ROOT = Path(__file__).parents[1] / "web" / "static"


def test_project_context_is_sent_with_each_ag_ui_run():
    script = (ROOT / "app.js").read_text(encoding="utf-8")
    page = (ROOT / "index.html").read_text(encoding="utf-8")

    assert 'project_context: projectContext' in script
    assert 'id="project-panel"' in page
    assert 'id="mobile-project-open"' in page
    assert 'apiFetch("/api/projects")' in script


def test_new_or_restored_tasks_clear_stale_progress_state():
    script = (ROOT / "app.js").read_text(encoding="utf-8")

    assert "async function newTask()" in script
    assert "resetWorkflow();" in script
    assert "elements.stopRun.hidden = true;" in script


def test_history_is_grouped_into_collapsible_project_conversation_tree():
    script = (ROOT / "app.js").read_text(encoding="utf-8")
    styles = (ROOT / "styles.css").read_text(encoding="utf-8")

    assert "conversation-project-header" in script
    assert 'item.project_context?.project_name' in script
    assert 'bigbox-collapsed-projects' in script
    assert ".conversation-project-children" in styles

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
    assert "project_id: item.project_id" in script
    assert "portable_key: item.portable_key" in script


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


def test_project_panel_manages_defaults_and_displays_effective_agents_rules():
    script = (ROOT / "app.js").read_text(encoding="utf-8")
    page = (ROOT / "index.html").read_text(encoding="utf-8")

    assert 'id="project-profile"' in page
    assert 'id="project-default-mode"' in page
    assert 'id="project-rule-list"' in page
    assert "loadProjectProfile" in script
    assert 'apiFetch("/api/projects/profile"' in script
    assert "rule.sha256.slice(0, 8)" in script
    assert "不会写入项目仓库" in script
    assert '"（项目默认）"' in script
    assert 'id="project-rule-editor"' in page
    assert 'id="project-rule-preview"' in page
    assert 'id="project-rule-apply"' in page
    assert 'apiFetch("/api/projects/guidance/preview"' in script
    assert 'apiFetch("/api/projects/guidance/apply"' in script
    assert "preview_token: guidancePreviewToken" in script
    assert 'id="project-rule-history-list"' in page
    assert "loadGuidanceHistory" in script
    assert "/api/projects/guidance/history" in script
    assert "必须重新预览 diff 才能恢复" in script
    assert 'id="project-rule-history-clear"' in page
    assert "deleteGuidanceHistory" in script
    assert "当前生效的 AGENTS 文件不会改变" in script

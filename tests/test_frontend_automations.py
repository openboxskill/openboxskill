from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_scheduled_task_management_has_real_controls_and_notifications():
    markup = (ROOT / "web" / "static" / "index.html").read_text(encoding="utf-8")
    script = (ROOT / "web" / "static" / "app.js").read_text(encoding="utf-8")

    assert 'data-config-tab="automations"' in markup
    assert 'id="automation-form"' in markup
    assert 'id="automation-list"' in markup
    assert 'id="notification-list"' in markup
    assert 'id="notification-center-open"' in markup
    assert 'id="automation-worktree"' in markup
    assert 'id="automation-missed-policy"' in markup
    assert 'id="automation-missed-grace"' in markup
    assert 'id="automation-catch-up-limit"' in markup
    assert 'id="automation-archive"' in markup
    assert 'id="automation-wake-toggle"' in markup
    assert 'id="automation-wake-status"' in markup
    assert 'apiFetch("/api/automations")' in script
    assert 'method: "PATCH"' in script
    assert 'method: "PUT"' in script
    assert 'method: "DELETE"' in script
    assert "/api/notifications/" in script
    assert 'apiFetch("/api/automation-wake"' in script
    assert "toggleAutomationWake" in script
    assert "loadUnreadNotifications" in script
    assert "new Notification" in script
    assert "run_in_worktree" in script
    assert "missed_run_policy" in script
    assert "missed_grace_seconds" in script
    assert "max_catch_up_runs" in script
    assert "archive_on_success" in script
    assert "手动运行不归档" in markup
    assert "/runs?limit=20" in script
    assert 'label: "AUTOMATION"' in script
    assert "!message.automation_id" in script


def test_scheduled_form_supports_all_persisted_schedule_kinds():
    markup = (ROOT / "web" / "static" / "index.html").read_text(encoding="utf-8")
    script = (ROOT / "web" / "static" / "app.js").read_text(encoding="utf-8")

    for kind in ("daily", "weekly", "interval", "once"):
        assert f'value="{kind}"' in markup
    assert "automationScheduleFromForm" in script
    assert "Intl.DateTimeFormat().resolvedOptions().timeZone" in script


def test_project_panel_can_create_and_safely_remove_managed_worktree():
    markup = (ROOT / "web" / "static" / "index.html").read_text(encoding="utf-8")
    script = (ROOT / "web" / "static" / "app.js").read_text(encoding="utf-8")

    assert 'id="project-worktree-create"' in markup
    assert 'id="project-worktree-remove"' in markup
    assert 'apiFetch("/api/worktrees"' in script
    assert "createProjectWorktree" in script
    assert "removeProjectWorktree" in script
    assert 'id="worktree-delivery"' in markup
    assert 'id="worktree-git-files"' in markup
    assert 'id="worktree-commit-message"' in markup
    assert 'id="worktree-pr-create"' in markup
    for action in ("stage", "unstage", "commit", "push", "pull-request"):
        assert f'"{action}"' in script
    assert "loadWorktreeDelivery" in script

"""Static regression checks for the Tianji Pavilion control center."""

from pathlib import Path

ROOT = Path(__file__).parents[1] / "web" / "static"


def test_capability_center_exposes_all_primary_realms():
    html = (ROOT / "index.html").read_text(encoding="utf-8")

    for pane in ("models", "agents", "permissions", "skills", "plugins", "mcp", "integrations"):
        assert f'data-config-pane="{pane}"' in html
        assert f'data-config-tab="{pane}"' in html
    assert 'id="skill-list"' in html
    assert 'id="mcp-form"' in html
    assert 'id="plugin-install-form"' in html
    assert 'id="plugin-list"' in html
    assert 'id="plugin-marketplace-list"' in html
    assert 'id="plugin-hook-list"' in html
    assert 'id="plugin-hook-events"' in html
    assert 'id="project-hook-layer"' in html
    assert 'id="plugin-publisher-form"' in html
    assert 'id="plugin-publisher-list"' in html
    assert 'id="mcp-list"' in html
    assert 'id="capability-health"' in html
    assert 'id="permission-form"' in html
    assert 'id="permission-execution-owner"' in html
    assert 'id="permission-denied-paths"' in html
    assert 'id="permission-read-only-paths"' in html
    assert 'id="permission-allowed-commands"' in html
    assert 'id="permission-denied-commands"' in html
    assert 'id="permission-events"' in html
    assert 'id="task-permission-form"' in html
    assert 'id="task-permission-roots"' in html
    assert 'id="task-permission-denied-paths"' in html
    assert 'id="task-permission-clear"' in html
    assert 'id="task-permission-simulator"' in html
    assert 'id="permission-simulator-result"' in html
    assert 'id="permission-history-list"' in html
    assert 'id="permission-history-outcome"' in html


def test_capability_center_frontend_calls_management_api():
    script = (ROOT / "app.js").read_text(encoding="utf-8")

    assert '`/api/capabilities${params.size ? `?${params}` : ""}`' in script
    assert "/api/capabilities/skills/" in script
    assert '"/api/capabilities/mcp"' in script
    assert '"/api/capabilities/plugins/install"' in script
    assert '"/api/capabilities/plugins/install-marketplace"' in script
    assert "renderPluginMarketplaces" in script
    assert "/api/capabilities/plugins/" in script
    assert "/api/capabilities/hooks/" in script
    assert "function renderPluginHooks()" in script
    assert "/api/capabilities/hooks/project-layer/trust" in script
    assert "/debug-preview" in script
    assert '"/api/capabilities/hooks/debug-execute"' in script
    assert "控制结果未应用到真实工具" in script
    assert "管理员锁定" in script
    assert '"/api/capabilities/plugin-publishers"' in script
    assert "/api/capabilities/plugin-publishers/" in script
    assert "trust_publisher" not in script
    assert 'apiFetch("/api/capabilities/permissions"' in script
    assert 'execution_owner: $("#permission-execution-owner").value' in script
    assert 'denied_paths: permissionLines("#permission-denied-paths")' in script
    assert 'allowed_commands: permissionCommandPrefixes' in script
    assert "/permissions`" in script
    assert "renderTaskPermissions" in script
    assert "permissionDecisionText" in script
    assert 'value.type === "permission_decision"' in script
    assert "permission_exception" in script
    assert "simulateTaskPermission" in script
    assert "/permission-simulations`" in script
    assert "/permission-events?${params}`" in script
    assert "renderPermissionHistory" in script
    assert "renderCapabilityInventory" in script
    assert "interaction_evidence" in script
    assert "观察证据" in script
    assert "testMcp" not in script  # action is handled by one delegated card listener


def test_cultivation_theme_has_responsive_and_motion_styles():
    styles = (ROOT / "usage.css").read_text(encoding="utf-8")

    assert ".model-panel.config-center" in styles
    assert ".array-glyph" in styles
    assert "@keyframes array-spin" in styles
    assert "@media(max-width:860px)" in styles


def test_main_console_uses_bright_cultivation_shell():
    styles = (ROOT / "styles.css").read_text(encoding="utf-8")

    assert "/* Bright immortal-cultivation shell */" in styles
    assert ".chat-workspace" in styles
    assert ".message-body" in styles
    assert 'font-family:"STKaiti","KaiTi",serif' in styles


def test_bright_shell_does_not_use_large_dark_interaction_surfaces():
    html = (ROOT / "index.html").read_text(encoding="utf-8")
    styles = (ROOT / "usage.css").read_text(encoding="utf-8")

    assert '<meta name="theme-color" content="#eaf5ef">' in html
    assert "/* Bright-surface normalization." in styles
    # --bright-* tokens now live in styles.css :root (consolidated in the
    # light-theme token cleanup); usage.css only references them.
    tokens = (ROOT / "styles.css").read_text(encoding="utf-8")
    assert "--bright-action:#d9eee5" in tokens
    assert ".new-task," in styles
    assert "#submit-button," in styles
    assert ".config-center-open{" in styles
    assert ".config-nav{" in styles
    assert ".usage-window-card," in styles
    assert ".integration-card," in styles
    assert ".model-diagnostics{" in styles
    assert ".switch i{border-color:#8ead9f;background:#e3f1eb}" in styles


def test_sidebar_exposes_durable_codex_style_session_management():
    html = (ROOT / "index.html").read_text(encoding="utf-8")
    script = (ROOT / "app.js").read_text(encoding="utf-8")
    styles = (ROOT / "styles.css").read_text(encoding="utf-8")

    assert 'id="archived-tasks-toggle"' in html
    assert 'id="history-load-more"' in html
    assert 'aria-label="显示已归档任务"' in html
    assert 'method: "PATCH"' in script
    for action in ("rename", "pin", "fork", "move", "archive", "restore", "delete"):
        assert f'addAction("{action}"' in script
    assert "include_archived=" in script
    assert "archived_only=" in script
    assert "offset=${offset}" in script
    assert "query=${encodeURIComponent(query)}" in script
    assert "loadHistory({append: true})" in script
    assert 'const VIEW_SYNC_KEY = "bigbox-view-sync"' in script
    assert 'new BroadcastChannel(VIEW_SYNC_KEY)' in script
    assert 'window.addEventListener("storage"' in script
    assert 'publishViewChange("run_settled", runThreadId)' in script
    assert "if (historyRefreshPromise) return historyRefreshPromise;" in script
    assert "document.hidden ? 30_000 : 5_000" in script
    assert "document.hidden ? 30_000 : 2_000" in script
    assert "scheduleHistoryRefresh();" in script
    assert "scheduleRemoteSync();" in script
    assert "const normalizedQuery = elements.search.value.trim().toLocaleLowerCase();" in script
    assert 'const TASK_DRAG_MIME = "application/x-bigbox-task+json"' in script
    assert "row.draggable = true" in script
    assert 'event.dataTransfer.setData(\n          TASK_DRAG_MIME' in script
    assert "/sidebar-order`" in script
    assert "before_thread_id: anchorThreadId" in script
    assert "after_thread_id: anchorThreadId" in script
    assert 'button.setAttribute("aria-keyshortcuts", "Alt+ArrowUp Alt+ArrowDown")' in script
    assert "function historyLaneKey(item)" in script
    assert "CSS.escape(item.thread_id)" in script
    assert 'class="task-drag-handle"' in script
    assert '? "待分配"' in script
    assert '.history-row.drop-before::before' in styles
    assert '.history-row.drop-after::after' in styles
    assert ".task-drag-handle" in styles
    assert ".history-row{position:relative;display:block;min-width:0}" in styles
    assert "grid-template-columns:14px minmax(0,1fr)" in styles
    assert ".history-row .history-item em" in styles
    assert "position:absolute;right:3px;top:50%;z-index:2" in styles
    assert "scrollbar-gutter:stable" in styles
    assert 'id="task-project-move-dialog"' in html
    assert "/project-move`" in script
    assert "reviewAndMoveSessionProject(item, group.context, group.name)" in script
    assert "/project-move/preview`" in script
    assert '"semantic_restart_goal"' in script
    assert '"retarget_automations"' in script
    assert '"remove_clean_worktrees"' in script
    assert "preview.has_unsafe_blockers" in script
    assert ".conversation-project-header.task-drop-target" in styles
    assert "/fork`" in script
    assert 'method: "DELETE"' in script
    assert ".session-actions" in styles
    assert ".history-row.pinned" in styles
    assert '[data-session-action="delete"]' in styles


def test_pull_request_review_checks_update_and_safe_merge_are_wired():
    html = (ROOT / "index.html").read_text(encoding="utf-8")
    script = (ROOT / "app.js").read_text(encoding="utf-8")
    styles = (ROOT / "styles.css").read_text(encoding="utf-8")

    for marker in (
        "worktree-pr-review", "worktree-pr-checks", "worktree-pr-conversation",
        "worktree-pr-update", "worktree-pr-merge", "worktree-pr-merge-method",
        "worktree-pr-collaboration-summary", "worktree-pr-add-reviewers",
        "worktree-pr-add-labels", "worktree-pr-milestone",
        "worktree-pr-collaboration-update",
        "worktree-pr-base-remote", "worktree-pr-head-remote", "worktree-pr-queue",
        "worktree-pr-dequeue",
        "worktree-pr-branch-update", "worktree-pr-branch-update-method",
        "worktree-pr-queue-priority", "worktree-pr-batch-refresh",
        "worktree-pr-batch-list", "worktree-pr-batch-apply",
        "worktree-pr-threads", "worktree-pr-files", "worktree-pr-stack-plan",
        "worktree-pr-stack-list", "worktree-pr-stack-refresh",
    ):
        assert marker in html
    assert "loadManagedPullRequest" in script
    assert "updateManagedPullRequest" in script
    assert "mergeManagedPullRequest" in script
    assert "updateManagedPullRequestCollaboration" in script
    assert "/pull-request/collaboration" in script
    assert "cross_repository" in script
    assert "head_remote_bound" in script
    assert "enqueueManagedPullRequest" in script
    assert "dequeueManagedPullRequest" in script
    assert "updateManagedPullRequestBranch" in script
    assert "loadManagedPullRequestBatch" in script
    assert "applyManagedPullRequestBatch" in script
    assert "/pull-request/update-branch" in script
    assert "/api/pull-requests/managed/batch" in script
    assert "/pull-request/queue" in script
    assert "/pull-request/review-thread" in script
    assert "/pull-request/file-viewed" in script
    assert "/pull-request/merge-group/retry-failed" in script
    assert 'id="worktree-pr-merge-group"' in html
    assert "/api/pull-requests/managed/stack" in script
    assert "expected_head_oid" in script
    assert "confirmed: true" in script
    assert "CHANGES_REQUESTED" in script
    assert 'class="project-panel-scroll"' in html
    assert ".project-panel-scroll{min-height:0;overflow:auto" in styles


def test_composer_exposes_server_persisted_plan_build_mode():
    html = (ROOT / "index.html").read_text(encoding="utf-8")
    script = (ROOT / "app.js").read_text(encoding="utf-8")

    assert 'id="collaboration-mode"' in html
    assert "Build · 可执行" in html
    assert "/mode`" in script
    assert "Plan 模式 · 服务端强制只读" in script
    assert "renderCollaborationMode(" in script
    assert 'session.metadata?.collaboration_mode || "build"' in script
    assert 'session.metadata?.collaboration_mode_source || "system"' in script

"""Protect the Web package's assembly and router boundaries."""

from __future__ import annotations

from pathlib import Path

from starlette.requests import Request

from config.settings import Settings
from web.app import create_app
from web.middleware import runtime_transition_request

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"

EXPECTED_API_ROUTES = {
    ("DELETE", "/api/projects/guidance/history"),
    ("DELETE", "/api/projects/guidance/history/{version_id}"),
    ("DELETE", "/api/projects/bindings"),
    ("DELETE", "/api/capabilities/mcp/{server_id}"),
    ("DELETE", "/api/capabilities/plugins/{plugin_id}"),
    ("DELETE", "/api/capabilities/plugin-publishers/{key_id}"),
    ("DELETE", "/api/automations/{automation_id}"),
    ("DELETE", "/api/knowledge/{name}"),
    ("DELETE", "/api/user-profile/fields/{field}"),
    ("GET", "/api/approvals"),
    ("GET", "/api/org-policy"),
    ("POST", "/api/org-policy/import"),
    ("POST", "/api/org-policy/refresh"),
    ("POST", "/api/org-policy/keys"),
    ("DELETE", "/api/org-policy/keys/{org_id}"),
    ("GET", "/api/org-policy/plugins"),
    ("POST", "/api/org-policy/audit/sync"),
    ("GET", "/api/org-policy/remote"),
    ("GET", "/api/org-approvals"),
    ("POST", "/api/org-approvals/{request_id}/response"),
    ("GET", "/api/permission-templates"),
    ("GET", "/api/automations"),
    ("GET", "/api/automation-wake"),
    ("GET", "/api/automations/{automation_id}/runs"),
    ("GET", "/api/attachments/{attachment_id}/content"),
    ("GET", "/api/capabilities"),
    ("GET", "/api/green-bottle/actions/{action_id}"),
    ("GET", "/api/health"),
    ("GET", "/api/history"),
    ("GET", "/api/integration-config"),
    ("GET", "/api/knowledge"),
    ("GET", "/api/interactions/{evidence_id}"),
    ("GET", "/api/interaction-drivers"),
    ("GET", "/api/interaction-drivers/plans"),
    ("POST", "/api/interaction-drivers/{driver_id}/install"),
    ("POST", "/api/interaction-drivers/{driver_id}/uninstall"),
    ("POST", "/api/interaction-drivers/{driver_id}/verify"),
    ("GET", "/api/computer-use/status"),
    ("GET", "/api/interaction-sessions"),
    ("POST", "/api/interaction-sessions"),
    ("POST", "/api/interaction-sessions/{session_id}/resume"),
    ("POST", "/api/interaction-sessions/{session_id}/close"),
    ("POST", "/api/interaction-sessions/profiles/{profile_ref}/clear"),
    ("GET", "/api/model-config"),
    ("GET", "/api/memories"),
    ("GET", "/api/memories/{memory_id}"),
    ("GET", "/api/notifications"),
    ("GET", "/api/projects"),
    ("GET", "/api/projects/guidance/file"),
    ("GET", "/api/projects/guidance/history"),
    ("GET", "/api/projects/guidance/history/{version_id}"),
    ("POST", "/api/projects/guidance/sync/export"),
    ("POST", "/api/projects/guidance/sync/imports"),
    ("GET", "/api/projects/guidance/sync/imports"),
    ("GET", "/api/projects/guidance/sync/imports/{import_id}"),
    ("POST", "/api/projects/guidance/sync/imports/{import_id}/discard"),
    ("POST", "/api/projects/guidance/sync/imports/{import_id}/commit"),
    ("GET", "/api/projects/guidance/sync/receipts"),
    ("GET", "/api/projects/binding-candidates"),
    ("GET", "/api/projects/bindings"),
    ("GET", "/api/projects/profile"),
    ("GET", "/api/projects/tree"),
    ("GET", "/api/runs/{run_id}"),
    ("GET", "/api/runs/{run_id}/interactions"),
    ("GET", "/api/sessions/{thread_id}"),
    ("GET", "/api/sessions/{thread_id}/handoff"),
    ("GET", "/api/sessions/{thread_id}/permission-events"),
    ("PATCH", "/api/sessions/{thread_id}"),
    ("DELETE", "/api/sessions/{thread_id}"),
    ("DELETE", "/api/sessions/{thread_id}/goal-handoff"),
    ("DELETE", "/api/sessions/{thread_id}/permissions"),
    ("DELETE", "/api/permission-templates/{template_id}"),
    ("DELETE", "/api/worktrees/{worktree_id}"),
    ("DELETE", "/api/worktrees/{worktree_id}/pull-request/queue"),
    ("GET", "/api/chat/queue/{thread_id}"),
    ("DELETE", "/api/chat/queue/{thread_id}"),
    ("GET", "/api/status"),
    ("GET", "/api/subagents/{subagent_id}"),
    ("GET", "/api/subagents/{subagent_id}/messages"),
    ("POST", "/api/subagents/{subagent_id}/messages"),
    ("POST", "/api/subagents/{subagent_id}/peer-messages"),
    ("POST", "/api/subagents/{subagent_id}/spawn"),
    ("PATCH", "/api/subagents/{subagent_id}"),
    ("GET", "/api/threads/{thread_id}/subagents"),
    ("GET", "/api/threads/{thread_id}/subagent-dag"),
    ("GET", "/api/threads/{thread_id}/subagent-timeline"),
    ("GET", "/api/threads/{thread_id}/subagent-handoff"),
    ("POST", "/api/threads/{thread_id}/subagent-handoff/resume"),
    ("POST", "/api/subagent-handoffs/import"),
    ("GET", "/api/threads/{thread_id}/goal"),
    ("GET", "/api/threads/{thread_id}/goal/events"),
    ("POST", "/api/threads/{thread_id}/goal/handoff"),
    ("GET", "/api/usage"),
    ("GET", "/api/usage/stats"),
    ("GET", "/api/usage/suggestions"),
    ("GET", "/api/user-profile"),
    ("GET", "/api/worktrees"),
    ("GET", "/api/worktrees/{worktree_id}/actions"),
    ("GET", "/api/worktrees/{worktree_id}/diff"),
    ("GET", "/api/worktrees/{worktree_id}/status"),
    ("GET", "/api/worktrees/{worktree_id}/pull-request"),
    ("POST", "/api/ag-ui"),
    ("POST", "/api/attachments"),
    ("POST", "/api/attachments/local"),
    ("POST", "/api/automations"),
    ("POST", "/api/automations/{automation_id}/run"),
    ("POST", "/api/capabilities/mcp"),
    ("POST", "/api/capabilities/plugins/install"),
    ("POST", "/api/capabilities/plugins/install-marketplace"),
    ("POST", "/api/capabilities/plugin-publishers"),
    ("POST", "/api/capabilities/hooks/{hook_id}/debug-preview"),
    ("POST", "/api/capabilities/hooks/debug-execute"),
    ("POST", "/api/capabilities/mcp/{server_id}/test"),
    ("POST", "/api/chat"),
    ("POST", "/api/chat/queue"),
    ("POST", "/api/sessions/{thread_id}/fork"),
    ("POST", "/api/sessions/{thread_id}/sidebar-order"),
    ("POST", "/api/sessions/{thread_id}/project-move"),
    ("POST", "/api/sessions/{thread_id}/project-move/preview"),
    ("POST", "/api/session-handoffs/import"),
    ("POST", "/api/sessions/{thread_id}/permission-simulations"),
    ("POST", "/api/green-bottle/apply"),
    ("POST", "/api/green-bottle/diagnose"),
    ("POST", "/api/knowledge-notes"),
    ("POST", "/api/messages/{message_id}/withdraw"),
    ("POST", "/api/memories/{memory_id}/forget"),
    ("POST", "/api/memories/{memory_id}/restore"),
    ("POST", "/api/mobile-history"),
    ("POST", "/api/mobile-project-tree"),
    ("POST", "/api/mobile-projects"),
    ("POST", "/api/model-probe"),
    ("POST", "/api/provider-circuits/{provider}/reset"),
    ("POST", "/api/projects/guidance/apply"),
    ("POST", "/api/projects/guidance/preview"),
    ("POST", "/api/projects/bindings"),
    ("POST", "/api/notifications/{notification_id}/read"),
    ("POST", "/api/runs/{run_id}/approvals/{approval_id}"),
    ("POST", "/api/runs/{run_id}/approvals/{approval_id}/resume"),
    ("POST", "/api/permission-templates"),
    ("POST", "/api/sessions/{thread_id}/permission-templates/{template_id}/apply"),
    ("POST", "/api/runs/{run_id}/stop"),
    ("POST", "/api/threads/{thread_id}/messages/{message_id}/withdraw"),
    ("POST", "/api/threads/{thread_id}/goal"),
    ("POST", "/api/goal-handoffs/import"),
    ("POST", "/api/transcribe"),
    ("POST", "/api/withdraw"),
    ("POST", "/api/worktrees"),
    ("POST", "/api/worktrees/{worktree_id}/commit"),
    ("POST", "/api/worktrees/{worktree_id}/pull-request"),
    ("POST", "/api/worktrees/{worktree_id}/pull-request/merge"),
    ("POST", "/api/worktrees/{worktree_id}/pull-request/queue"),
    ("POST", "/api/worktrees/{worktree_id}/pull-request/update-branch"),
    ("POST", "/api/pull-requests/managed/batch/status"),
    ("POST", "/api/pull-requests/managed/stack/plan"),
    ("POST", "/api/pull-requests/managed/stack/refresh"),
    ("POST", "/api/pull-requests/managed/stack/conflict-preview"),
    ("POST", "/api/worktrees/{worktree_id}/pull-request/conflicts/workspace"),
    ("POST", "/api/worktrees/{worktree_id}/pull-request/conflicts/resolve"),
    ("GET", "/api/worktrees/{worktree_id}/pull-request/check-recovery"),
    ("POST", "/api/worktrees/{worktree_id}/push"),
    ("POST", "/api/worktrees/{worktree_id}/stage"),
    ("POST", "/api/worktrees/{worktree_id}/unstage"),
    ("PUT", "/api/capabilities/mcp/{server_id}"),
    ("PUT", "/api/capabilities/plugins/{plugin_id}/enabled"),
    ("PUT", "/api/capabilities/plugins/{plugin_id}/trust"),
    ("PUT", "/api/capabilities/hooks/{hook_id}"),
    ("PUT", "/api/capabilities/hooks/project-layer/trust"),
    ("PUT", "/api/capabilities/permissions"),
    ("PUT", "/api/permission-templates/{template_id}"),
    ("PUT", "/api/capabilities/skills/{skill_id}"),
    ("PUT", "/api/integration-config"),
    ("PUT", "/api/model-config"),
    ("PUT", "/api/projects/profile"),
    ("PUT", "/api/sessions/{thread_id}/mode"),
    ("PUT", "/api/sessions/{thread_id}/permissions"),
    ("PUT", "/api/user-profile/fields/{field}"),
    ("PUT", "/api/automations/{automation_id}"),
    ("PUT", "/api/automation-wake"),
    ("PATCH", "/api/threads/{thread_id}/goal"),
    ("PATCH", "/api/automations/{automation_id}"),
    ("PATCH", "/api/worktrees/{worktree_id}/pull-request"),
    ("PATCH", "/api/worktrees/{worktree_id}/pull-request/collaboration"),
    ("PATCH", "/api/worktrees/{worktree_id}/pull-request/file-viewed"),
    ("PATCH", "/api/worktrees/{worktree_id}/pull-request/review-thread"),
    ("POST", "/api/worktrees/{worktree_id}/pull-request/merge-group/retry-failed"),
    ("PATCH", "/api/pull-requests/managed/batch/collaboration"),
}


def test_web_route_contract_is_unchanged_by_package_split():
    app = create_app(Settings(_env_file=None, checkpoint_enabled=False))
    actual = {
        (method, route.path)
        for route in app.routes
        if route.path.startswith("/api/")
        and route.path not in {"/api/docs", "/api/openapi.json"}
        for method in route.methods
        if method != "HEAD"
    }

    assert actual == EXPECTED_API_ROUTES


def test_web_app_is_only_an_assembly_layer():
    app_source = (WEB / "app.py").read_text(encoding="utf-8")

    assert len(app_source.splitlines()) < 150
    assert "include_router" in app_source
    assert "@app.post(" not in app_source
    assert "@app.put(" not in app_source
    assert "@app.delete(" not in app_source


def test_web_routes_remain_bounded_and_do_not_decide_workflow():
    for path in (WEB / "routes").glob("*.py"):
        assert len(path.read_text(encoding="utf-8").splitlines()) < 400

    all_source = "\n".join(
        path.read_text(encoding="utf-8")
        for path in WEB.rglob("*.py")
    )
    assert "AgentRouter" not in all_source
    assert "build_execution_plan" not in all_source
    assert "from core.router" not in all_source
    assert "from core.autonomy" not in all_source


def test_plugin_publisher_key_changes_use_runtime_transition_lease():
    def request(method: str, path: str) -> Request:
        return Request(
            {
                "type": "http",
                "method": method,
                "path": path,
                "query_string": b"",
                "headers": [],
            }
        )

    assert runtime_transition_request(
        request("POST", "/api/capabilities/plugin-publishers")
    )
    assert runtime_transition_request(
        request("DELETE", "/api/capabilities/plugin-publishers/key")
    )

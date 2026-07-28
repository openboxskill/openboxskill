"""Protect the Web package's assembly and router boundaries."""

from __future__ import annotations

from pathlib import Path

from config.settings import Settings
from web.app import create_app

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"

EXPECTED_API_ROUTES = {
    ("DELETE", "/api/capabilities/mcp/{server_id}"),
    ("GET", "/api/approvals"),
    ("GET", "/api/attachments/{attachment_id}/content"),
    ("GET", "/api/capabilities"),
    ("GET", "/api/green-bottle/actions/{action_id}"),
    ("GET", "/api/health"),
    ("GET", "/api/history"),
    ("GET", "/api/integration-config"),
    ("GET", "/api/model-config"),
    ("GET", "/api/projects"),
    ("GET", "/api/projects/tree"),
    ("GET", "/api/runs/{run_id}"),
    ("GET", "/api/sessions/{thread_id}"),
    ("DELETE", "/api/sessions/{thread_id}"),
    ("GET", "/api/status"),
    ("GET", "/api/usage"),
    ("POST", "/api/ag-ui"),
    ("POST", "/api/attachments"),
    ("POST", "/api/attachments/local"),
    ("POST", "/api/capabilities/mcp"),
    ("POST", "/api/capabilities/mcp/{server_id}/test"),
    ("POST", "/api/chat"),
    ("POST", "/api/green-bottle/apply"),
    ("POST", "/api/green-bottle/diagnose"),
    ("POST", "/api/knowledge-notes"),
    ("POST", "/api/mobile-history"),
    ("POST", "/api/mobile-project-tree"),
    ("POST", "/api/mobile-projects"),
    ("POST", "/api/runs/{run_id}/approvals/{approval_id}"),
    ("POST", "/api/runs/{run_id}/stop"),
    ("POST", "/api/transcribe"),
    ("PUT", "/api/capabilities/mcp/{server_id}"),
    ("PUT", "/api/capabilities/permissions"),
    ("PUT", "/api/capabilities/skills/{skill_id}"),
    ("PUT", "/api/integration-config"),
    ("PUT", "/api/model-config"),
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

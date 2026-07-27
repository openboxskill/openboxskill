"""Verify that local Web APIs fail closed behind a process token."""

from __future__ import annotations

import logging

from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from config.settings import Settings
from web.app import create_app

TOKEN = "test-local-session-token"


def _app(tmp_path, *, token=TOKEN):
    settings = Settings(
        _env_file=None,
        llm_provider="local",
        memory_backend="local",
        bigbox_memory_dir=tmp_path / "data",
    )
    return create_app(settings, auth_token=token)


def _concrete_path(path: str) -> str:
    return (
        path.replace("{skill_id}", "missing")
        .replace("{server_id}", "missing")
        .replace("{attachment_id}", "missing")
        .replace("{run_id}", "missing")
        .replace("{approval_id}", "missing")
        .replace("{thread_id}", "missing")
    )


def test_every_non_health_api_route_rejects_missing_token(tmp_path):
    app = _app(tmp_path)
    routes = [
        route
        for route in app.routes
        if isinstance(route, APIRoute)
        and route.path.startswith("/api/")
        and route.path != "/api/health"
    ]

    with TestClient(app) as client:
        responses = []
        for route in routes:
            method = next(
                method
                for method in sorted(route.methods or {"GET"})
                if method not in {"HEAD", "OPTIONS"}
            )
            responses.append(
                client.request(method, _concrete_path(route.path))
            )

    assert routes
    assert {response.status_code for response in responses} == {401}


def test_bearer_token_succeeds_and_wrong_token_fails(tmp_path):
    with TestClient(_app(tmp_path)) as client:
        accepted = client.get(
            "/api/status",
            headers={"Authorization": f"Bearer {TOKEN}"},
        )
        rejected = client.get(
            "/api/status",
            headers={"Authorization": "Bearer wrong"},
        )

    assert accepted.status_code == 200
    assert rejected.status_code == 401


def test_query_token_is_only_accepted_for_index(tmp_path):
    with TestClient(_app(tmp_path)) as client:
        index = client.get("/", params={"token": TOKEN})
        bad_index = client.get("/", params={"token": "wrong"})
        api_query = client.get("/api/status", params={"token": TOKEN})

    assert index.status_code == 200
    assert bad_index.status_code == 401
    assert api_query.status_code == 401


def test_health_is_exempt_and_auth_can_be_explicitly_disabled(tmp_path):
    with TestClient(_app(tmp_path)) as protected:
        health = protected.get("/api/health")
    with TestClient(_app(tmp_path, token=None)) as disabled:
        status = disabled.get("/api/status")

    assert health.status_code == 200
    assert status.status_code == 200


def test_mobile_adapter_endpoints_are_not_naked_exemptions(tmp_path):
    with TestClient(_app(tmp_path)) as client:
        missing = client.post("/api/mobile-history", json={})
        accepted = client.post(
            "/api/mobile-history",
            json={},
            headers={"Authorization": f"Bearer {TOKEN}"},
        )

    assert missing.status_code == 401
    assert accepted.status_code == 200


def test_token_is_not_written_to_application_logs(caplog, tmp_path):
    caplog.set_level(logging.DEBUG)

    with TestClient(_app(tmp_path)) as client:
        client.get(
            "/api/status",
            headers={"Authorization": f"Bearer {TOKEN}"},
        )

    assert TOKEN not in caplog.text


def test_frontend_stores_launch_token_and_authenticates_api_fetches(tmp_path):
    with TestClient(_app(tmp_path, token=None)) as client:
        script = client.get("/static/app.js")

    assert 'sessionStorage.setItem("bigbox-session-token"' in script.text
    assert "window.history.replaceState" in script.text
    assert 'headers.set("Authorization", `Bearer ${token}`)' in script.text
    assert "window.fetch" in script.text

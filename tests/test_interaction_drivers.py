"""Acceptance tests for built-in interaction drivers and page sessions."""

from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from capabilities.manager import CapabilityManager
from config.settings import Settings
from core.interaction_drivers import (
    COMPUTER_DRIVER,
    DriverInstallError,
    DriverInstallManager,
    computer_use_status,
)
from core.interaction_evidence import InteractionEvidenceStore
from core.interaction_sessions import (
    InteractionSessionStore,
    SessionError,
    normalize_origin,
)
from tools.interaction import InteractionSpec
from web.app import create_app


def make_package(
    base: Path,
    driver_id: str = "edge_cdp_attach",
    version: str = "1.0.0",
    *,
    payload: bytes = b"driver-binary",
) -> tuple[Path, str]:
    """Build a local mock driver package (manifest + payload) and its digest."""
    package = base / f"{driver_id}-{version}-{len(payload)}.zip"
    manifest = json.dumps({"driver_id": driver_id, "version": version})
    with zipfile.ZipFile(package, "w") as archive:
        archive.writestr("driver.json", manifest)
        archive.writestr("bin/driver.exe", payload)
    return package, hashlib.sha256(package.read_bytes()).hexdigest()


def make_manager(tmp_path: Path, **kwargs) -> DriverInstallManager:
    return DriverInstallManager(
        tmp_path / "drivers.sqlite",
        install_root=tmp_path / "drivers",
        profile_root=tmp_path / "profiles",
        **kwargs,
    )


def make_sessions(
    tmp_path: Path, manager: DriverInstallManager, **kwargs
) -> InteractionSessionStore:
    return InteractionSessionStore(
        tmp_path / "sessions.sqlite",
        profiles_root=tmp_path / "profiles",
        drivers=manager,
        **kwargs,
    )


def install_browser_driver(
    manager: DriverInstallManager, tmp_path: Path, version: str = "1.0.0"
) -> dict:
    package, digest = make_package(tmp_path, version=version)
    return manager.install(
        "edge_cdp_attach", package_path=package, sha256=digest, version=version
    )


# -- plan comparison ----------------------------------------------------------


def test_plan_comparison_persists_and_selects_minimal_defaults(tmp_path):
    manager = make_manager(tmp_path)
    comparison = manager.plan_comparison()

    plans = {plan["driver_id"]: plan for plan in comparison["plans"]}
    assert plans["edge_cdp_attach"]["is_default"] is True
    assert plans["edge_cdp_attach"]["offline_installable"] is True
    assert plans["edge_cdp_attach"]["package_mb"] < plans["playwright_bundle"]["package_mb"]
    assert plans["playwright_bundle"]["offline_installable"] is False
    assert plans[COMPUTER_DRIVER]["surface"] == "computer"
    for plan in plans.values():
        assert plan["extra_permissions"]
        assert plan["evidence_capability"]
    # Persisted: a fresh manager on the same database reads the same snapshot.
    reopened = make_manager(tmp_path)
    assert reopened.plan_comparison()["plans"] == comparison["plans"]
    manager.close()
    reopened.close()


# -- install pipeline -----------------------------------------------------------


def test_install_valid_package_succeeds(tmp_path):
    manager = make_manager(tmp_path)
    state = install_browser_driver(manager, tmp_path)

    assert state["status"] == "installed"
    assert state["installed_version"] == "1.0.0"
    target = tmp_path / "drivers" / "edge_cdp_attach"
    assert (target / "driver.json").is_file()
    assert (target / "bin" / "driver.exe").read_bytes() == b"driver-binary"
    manager.close()


def test_install_rejects_hash_mismatch(tmp_path):
    manager = make_manager(tmp_path)
    package, _ = make_package(tmp_path)

    with pytest.raises(DriverInstallError, match="hash_mismatch"):
        manager.install(
            "edge_cdp_attach", package_path=package, sha256="0" * 64, version="1.0.0"
        )
    state = manager.state("edge_cdp_attach")
    assert state["status"] == "failed"
    assert not (tmp_path / "drivers" / "edge_cdp_attach").exists()
    manager.close()


def test_install_rejects_path_traversal_entries(tmp_path):
    manager = make_manager(tmp_path)
    evil = tmp_path / "evil.zip"
    with zipfile.ZipFile(evil, "w") as archive:
        archive.writestr("driver.json", json.dumps({"driver_id": "x", "version": "1"}))
        archive.writestr("../evil.txt", "escape")
    digest = hashlib.sha256(evil.read_bytes()).hexdigest()

    with pytest.raises(DriverInstallError, match="unsafe_package_entry"):
        manager.install(
            "edge_cdp_attach", package_path=evil, sha256=digest, version="1.0.0"
        )
    assert not (tmp_path / "evil.txt").exists()
    assert manager.state("edge_cdp_attach")["status"] == "failed"
    manager.close()


def test_failed_upgrade_rolls_back_to_working_installation(tmp_path):
    manager = make_manager(tmp_path)
    install_browser_driver(manager, tmp_path, version="1.0.0")
    package, _ = make_package(tmp_path, version="2.0.0", payload=b"v2")

    with pytest.raises(DriverInstallError, match="hash_mismatch"):
        manager.install(
            "edge_cdp_attach", package_path=package, sha256="0" * 64, version="2.0.0"
        )
    state = manager.state("edge_cdp_attach")
    assert state["status"] == "installed"
    assert state["installed_version"] == "1.0.0"
    assert state["error"]
    assert (tmp_path / "drivers" / "edge_cdp_attach" / "bin" / "driver.exe").read_bytes() == (
        b"driver-binary"
    )
    manager.close()


def test_uninstall_terminates_processes_and_removes_lock_files(tmp_path):
    terminated: list[str] = []
    manager = make_manager(tmp_path, process_terminator=lambda driver: terminated.append(driver) or ["proc"])
    install_browser_driver(manager, tmp_path)
    profile = tmp_path / "profiles" / "prof_demo"
    (profile / "Default").mkdir(parents=True)
    (profile / "SingletonLock").write_text("pid", encoding="utf-8")
    (profile / "Default" / "lockfile").write_text("pid", encoding="utf-8")

    state = manager.uninstall("edge_cdp_attach")

    assert state["status"] == "not_installed"
    assert terminated == ["edge_cdp_attach"]
    assert not (tmp_path / "drivers" / "edge_cdp_attach").exists()
    assert not (profile / "SingletonLock").exists()
    assert not (profile / "Default" / "lockfile").exists()
    manager.close()


def test_post_install_drift_is_detected_and_recovers(tmp_path):
    manager = make_manager(tmp_path)
    install_browser_driver(manager, tmp_path)

    target = tmp_path / "drivers" / "edge_cdp_attach" / "bin" / "driver.exe"
    target.write_bytes(b"tampered")
    assert manager.verify("edge_cdp_attach")["status"] == "drifted"

    target.write_bytes(b"driver-binary")
    assert manager.verify("edge_cdp_attach")["status"] == "installed"
    manager.close()


# -- computer use gating ---------------------------------------------------------


def test_computer_use_requires_windows_and_installed_driver(tmp_path):
    manager = make_manager(tmp_path)

    other_os = computer_use_status(manager, platform="linux")
    assert other_os["available"] is False
    assert "requires_windows" in other_os["reasons"]
    assert other_os["notice"]

    windows_missing = computer_use_status(manager, platform="win32")
    assert windows_missing["available"] is False
    assert windows_missing["reasons"] == ["driver_not_installed"]
    assert "前台窗口" in windows_missing["notice"]
    assert "审批" in windows_missing["notice"]

    package, digest = make_package(tmp_path, driver_id=COMPUTER_DRIVER, version="1.0.0")
    manager.install(COMPUTER_DRIVER, package_path=package, sha256=digest, version="1.0.0")
    ready = computer_use_status(manager, platform="win32")
    assert ready["available"] is True
    assert ready["reasons"] == []
    assert ready["permission_scope"] == ["ui_automation", "foreground_window", "screenshot"]
    manager.close()


# -- sessions ------------------------------------------------------------------


def test_sessions_are_isolated_per_thread_and_surface(tmp_path):
    manager = make_manager(tmp_path)
    install_browser_driver(manager, tmp_path)
    sessions = make_sessions(tmp_path, manager)

    first = sessions.create_session(
        surface="browser",
        driver_id="edge_cdp_attach",
        origin="https://example.com/path?q=1",
        thread_id="thread-a",
        tab_title="Example",
    )
    second = sessions.create_session(
        surface="browser",
        driver_id="edge_cdp_attach",
        origin="https://other.test",
        thread_id="thread-b",
    )

    assert first["origin"] == "https://example.com"
    assert first["driver_version"] == "1.0.0"
    assert {s["session_id"] for s in sessions.list_sessions(thread_id="thread-a")} == {
        first["session_id"]
    }
    assert {s["session_id"] for s in sessions.list_sessions(thread_id="thread-b")} == {
        second["session_id"]
    }
    assert len(sessions.list_sessions()) == 2
    # Payloads carry restricted metadata only: no cookies, bodies, or local paths.
    forbidden = {"cookies", "password", "content", "screenshot", "local_path", "page_body"}
    for payload in [*sessions.list_sessions(), *sessions.list_profiles()]:
        assert forbidden.isdisjoint(payload)
    sessions.close()
    manager.close()


def test_resume_issues_fresh_run_and_stale_evidence_cannot_authorize(tmp_path):
    manager = make_manager(tmp_path)
    install_browser_driver(manager, tmp_path)
    sessions = make_sessions(tmp_path, manager)
    evidence = InteractionEvidenceStore(tmp_path / "evidence.sqlite")

    session = sessions.create_session(
        surface="browser",
        driver_id="edge_cdp_attach",
        origin="https://example.com",
        thread_id="thread-a",
    )
    old_run = "run-before-restart"
    observation = evidence.record(
        run_id=old_run,
        tool_call_id="observe-1",
        tool_name="browser_snapshot",
        spec=InteractionSpec("browser", "observe", "snapshot"),
        arguments={"url": "https://example.com"},
        result={"output": "page"},
        success=True,
        approval="not_required",
        action_id=None,
        observation_id_before=None,
    )
    sessions._write_session(  # persist last evidence hash like the runtime would
        session["session_id"], last_evidence_hash=observation["evidence_id"]
    )

    resumed = sessions.resume_session(session["session_id"], origin="https://example.com")

    assert resumed["run_id"] != old_run
    assert resumed["observation_required"] is True
    assert resumed["evidence_carried_over"] is False
    # The act gate reads latest_observation(run_id, surface): the resumed run has none.
    assert evidence.latest_observation(resumed["run_id"], "browser") is None
    assert evidence.latest_observation(old_run, "browser") is not None
    assert sessions.get_session(session["session_id"])["last_evidence_hash"] is None
    evidence.close()
    sessions.close()
    manager.close()


def test_resume_rejects_origin_mismatch(tmp_path):
    manager = make_manager(tmp_path)
    install_browser_driver(manager, tmp_path)
    sessions = make_sessions(tmp_path, manager)
    session = sessions.create_session(
        surface="browser",
        driver_id="edge_cdp_attach",
        origin="https://example.com",
        thread_id="thread-a",
    )

    with pytest.raises(SessionError, match="origin_mismatch"):
        sessions.resume_session(session["session_id"], origin="https://evil.example.com")
    sessions.close()
    manager.close()


def test_resume_rejects_drifted_driver_and_unreachable_page(tmp_path):
    manager = make_manager(tmp_path)
    install_browser_driver(manager, tmp_path)
    sessions = make_sessions(tmp_path, manager, reachability_probe=lambda _s: True)
    session = sessions.create_session(
        surface="browser",
        driver_id="edge_cdp_attach",
        origin="https://example.com",
        thread_id="thread-a",
    )

    target = tmp_path / "drivers" / "edge_cdp_attach" / "bin" / "driver.exe"
    target.write_bytes(b"tampered")
    with pytest.raises(SessionError, match="driver_drifted"):
        sessions.resume_session(session["session_id"], origin="https://example.com")

    target.write_bytes(b"driver-binary")
    probing = make_sessions(
        tmp_path, manager, reachability_probe=lambda _s: False
    )
    with pytest.raises(SessionError, match="page_unreachable"):
        probing.resume_session(session["session_id"], origin="https://example.com")
    probing.close()
    sessions.close()
    manager.close()


def test_resume_rejects_profile_owned_by_another_user(tmp_path):
    manager = make_manager(tmp_path)
    install_browser_driver(manager, tmp_path)
    sessions = make_sessions(tmp_path, manager, owner="alice", machine="host-1")
    session = sessions.create_session(
        surface="browser",
        driver_id="edge_cdp_attach",
        origin="https://example.com",
        thread_id="thread-a",
    )

    foreign = make_sessions(tmp_path, manager, owner="bob", machine="host-1")
    with pytest.raises(SessionError, match="profile_ownership_mismatch"):
        foreign.resume_session(session["session_id"], origin="https://example.com")
    foreign.close()
    sessions.close()
    manager.close()


def test_close_session_failure_is_recoverable_and_locks_are_removed(tmp_path):
    calls = {"count": 0}

    def flaky_terminator(_subject: str) -> list[str]:
        calls["count"] += 1
        if calls["count"] == 1:
            raise RuntimeError("process busy")
        return ["browser-proc"]

    manager = make_manager(tmp_path)
    install_browser_driver(manager, tmp_path)
    sessions = make_sessions(tmp_path, manager, process_terminator=flaky_terminator)
    session = sessions.create_session(
        surface="browser",
        driver_id="edge_cdp_attach",
        origin="https://example.com",
        thread_id="thread-a",
    )
    profile_dir = tmp_path / "profiles" / session["profile_ref"]
    (profile_dir / "SingletonLock").write_text("pid", encoding="utf-8")

    with pytest.raises(SessionError, match="close_failed"):
        sessions.close_session(session["session_id"])
    assert sessions.get_session(session["session_id"])["status"] == "active"

    closed = sessions.close_session(session["session_id"])
    assert closed["status"] == "closed"
    assert closed["terminated_processes"] == ["browser-proc"]
    assert closed["removed_lock_files"] == ["SingletonLock"]
    assert not (profile_dir / "SingletonLock").exists()
    sessions.close()
    manager.close()


def test_clear_profile_failure_is_retryable(tmp_path):
    calls = {"count": 0}

    def flaky_terminator(_subject: str) -> list[str]:
        calls["count"] += 1
        if calls["count"] == 1:
            raise RuntimeError("still running")
        return ["browser-proc"]

    manager = make_manager(tmp_path)
    install_browser_driver(manager, tmp_path)
    sessions = make_sessions(tmp_path, manager, process_terminator=flaky_terminator)
    session = sessions.create_session(
        surface="browser",
        driver_id="edge_cdp_attach",
        origin="https://example.com",
        thread_id="thread-a",
    )
    profile_dir = tmp_path / "profiles" / session["profile_ref"]
    (profile_dir / "SingletonLock").write_text("pid", encoding="utf-8")
    (profile_dir / "data.bin").write_bytes(b"profile-data")

    with pytest.raises(SessionError, match="terminate_failed"):
        sessions.clear_profile(session["profile_ref"])
    assert sessions.get_profile(session["profile_ref"])["status"] == "clear_failed"

    cleared = sessions.clear_profile(session["profile_ref"])
    assert cleared["status"] == "cleared"
    assert cleared["removed_lock_files"] == ["SingletonLock"]
    assert list(profile_dir.iterdir()) == []
    sessions.close()
    manager.close()


def test_normalize_origin_accepts_only_http_origins():
    assert normalize_origin("HTTPS://Example.COM:443/page") == "https://example.com"
    assert normalize_origin("http://example.com:8080/x") == "http://example.com:8080"
    with pytest.raises(ValueError):
        normalize_origin("file:///etc/passwd")
    with pytest.raises(ValueError):
        normalize_origin("https://")


# -- API contract -----------------------------------------------------------------


def make_client(tmp_path: Path) -> TestClient:
    package_root = tmp_path / "packages"
    package_root.mkdir(exist_ok=True)
    settings = Settings(
        _env_file=None,
        llm_provider="local",
        memory_backend="local",
        bigbox_memory_dir=tmp_path / "data",
        goal_continuation_enabled=False,
        interaction_driver_package_root=package_root,
    )
    skill_root = tmp_path / "skills"
    (skill_root / "demo").mkdir(parents=True)
    (skill_root / "demo" / "SKILL.md").write_text(
        "---\nname: Demo\ndescription: Demo skill\n---\n", encoding="utf-8"
    )
    capabilities = CapabilityManager(
        tmp_path / "capabilities.json",
        skill_roots=[skill_root],
        plugin_roots=[],
        managed_plugin_root=tmp_path / "plugins",
    )
    return TestClient(
        create_app(settings, env_path=tmp_path / ".env", capability_manager=capabilities)
    )


def test_driver_api_requires_explicit_confirmation_and_fixed_source(tmp_path):
    client = make_client(tmp_path)
    package_root = tmp_path / "packages"
    package, digest = make_package(package_root)

    plans = client.get("/api/interaction-drivers/plans")
    assert plans.status_code == 200
    assert any(p["is_default"] for p in plans.json()["plans"])

    states = client.get("/api/interaction-drivers")
    assert states.status_code == 200
    assert {item["status"] for item in states.json()["items"]} == {"not_installed"}

    body = {"package_path": str(package), "sha256": digest, "version": "1.0.0"}
    unconfirmed = client.post("/api/interaction-drivers/edge_cdp_attach/install", json=body)
    assert unconfirmed.status_code == 400

    outside, outside_digest = make_package(tmp_path, version="9.9.9")
    rejected = client.post(
        "/api/interaction-drivers/edge_cdp_attach/install",
        json={
            "package_path": str(outside),
            "sha256": outside_digest,
            "version": "9.9.9",
            "confirm": True,
        },
    )
    assert rejected.status_code == 403

    installed = client.post(
        "/api/interaction-drivers/edge_cdp_attach/install", json={**body, "confirm": True}
    )
    assert installed.status_code == 200
    assert installed.json()["status"] == "installed"

    verify = client.post("/api/interaction-drivers/edge_cdp_attach/verify")
    assert verify.json()["status"] == "installed"

    uninstalled = client.post("/api/interaction-drivers/edge_cdp_attach/uninstall")
    assert uninstalled.json()["status"] == "not_installed"


def test_driver_api_rejects_bad_hash_without_touching_state(tmp_path):
    client = make_client(tmp_path)
    package, _ = make_package(tmp_path / "packages")

    response = client.post(
        "/api/interaction-drivers/edge_cdp_attach/install",
        json={
            "package_path": str(package),
            "sha256": "0" * 64,
            "version": "1.0.0",
            "confirm": True,
        },
    )
    assert response.status_code == 422
    assert "hash_mismatch" in response.json()["detail"]
    states = {i["driver_id"]: i for i in client.get("/api/interaction-drivers").json()["items"]}
    assert states["edge_cdp_attach"]["status"] == "failed"
    assert not (tmp_path / "data" / "drivers" / "edge_cdp_attach").exists()


def test_session_api_lifecycle_and_computer_use_status(tmp_path):
    client = make_client(tmp_path)
    package, digest = make_package(tmp_path / "packages")
    client.post(
        "/api/interaction-drivers/edge_cdp_attach/install",
        json={
            "package_path": str(package),
            "sha256": digest,
            "version": "1.0.0",
            "confirm": True,
        },
    )

    status = client.get("/api/computer-use/status")
    assert status.status_code == 200
    assert status.json()["available"] is False
    assert status.json()["notice"]

    created = client.post(
        "/api/interaction-sessions",
        json={
            "surface": "browser",
            "driver_id": "edge_cdp_attach",
            "origin": "https://example.com/app",
            "thread_id": "thread-api",
            "tab_title": "Example",
        },
    )
    assert created.status_code == 200
    session = created.json()
    assert session["origin"] == "https://example.com"
    assert "local_path" not in json.dumps(session)

    listed = client.get("/api/interaction-sessions", params={"thread_id": "thread-api"})
    assert listed.json()["count"] == 1

    resumed = client.post(
        f"/api/interaction-sessions/{session['session_id']}/resume",
        json={"origin": "https://example.com"},
    )
    assert resumed.status_code == 200
    assert resumed.json()["observation_required"] is True

    mismatch = client.post(
        f"/api/interaction-sessions/{session['session_id']}/resume",
        json={"origin": "https://other.test"},
    )
    assert mismatch.status_code == 409
    assert "origin_mismatch" in mismatch.json()["detail"]

    closed = client.post(f"/api/interaction-sessions/{session['session_id']}/close")
    assert closed.json()["status"] == "closed"

    cleared = client.post(
        f"/api/interaction-sessions/profiles/{session['profile_ref']}/clear"
    )
    assert cleared.status_code == 200
    assert cleared.json()["status"] == "cleared"

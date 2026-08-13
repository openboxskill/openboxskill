"""Tests for the real built-in driver packages and Work Agent driver tools."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from agents.work_agent import WorkAgent
from config.settings import Settings
from core.approval import ApprovalBroker
from core.interaction_driver_packages import (
    BUILTIN_PACKAGES,
    build_builtin_package,
    builtin_package_version,
)
from core.interaction_drivers import (
    BROWSER_DRIVER,
    COMPUTER_DRIVER,
    DriverInstallManager,
)
from core.interaction_evidence import InteractionEvidenceStore
from core.interaction_sessions import InteractionSessionStore
from tools.defaults import build_workspace_tools
from tools.driver_tools import (
    DriverToolContext,
    DriverToolError,
    build_driver_tools,
)
from tools.interaction import InteractionSpec, get_interaction_spec
from tools.risk import resolve_tool_risk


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


def install_builtin(manager: DriverInstallManager, tmp_path: Path, driver_id: str) -> dict:
    package, digest = build_builtin_package(driver_id, output_dir=tmp_path / "packages")
    return manager.install(
        driver_id,
        package_path=package,
        sha256=digest,
        version=builtin_package_version(driver_id),
    )


class FakeRunner:
    """Stand-in for the helper subprocess; records argv and answers by command."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def __call__(self, argv: list[str], timeout: float) -> dict:
        self.calls.append(list(argv))
        command = argv[2]
        if command == "act":
            return {
                "ok": True,
                "action": argv[argv.index("--action") + 1],
                "performed": True,
            }
        payloads = {
            "launch": {
                "ok": True,
                "port": 49222,
                "pid": 1234,
                "browser": "msedge.exe",
                "browser_version": "Edg/test",
                "headless": True,
            },
            "observe": {
                "ok": True,
                "origin": "https://example.com",
                "title": "Example",
                "dom_hash": "deadbeef",
                "ready_state": "complete",
                "element_count": 7,
                "target_id": "target-1",
            },
            "navigate": {
                "ok": True,
                "origin": "https://example.com",
                "title": "Example",
                "dom_hash": "beefdead",
                "ready_state": "complete",
            },
        }
        return dict(payloads[command])


def fake_model(script: list[tuple[str, dict]]):
    class Bound:
        def __init__(self) -> None:
            self.calls = 0

        def invoke(self, _messages):
            self.calls += 1
            if self.calls <= len(script):
                name, args = script[self.calls - 1]
                return SimpleNamespace(
                    content="",
                    tool_calls=[{"id": f"call-{self.calls}", "name": name, "args": args}],
                )
            return SimpleNamespace(content="完成。", tool_calls=[])

    class Model:
        def __init__(self) -> None:
            self.bound = Bound()

        def bind_tools(self, _tools):
            return self.bound

    return Model()


def bound_browser_setup(tmp_path):
    """Real installed browser driver + session store + pre-bound tool context."""
    manager = make_manager(tmp_path)
    sessions = make_sessions(tmp_path, manager)
    install_builtin(manager, tmp_path, BROWSER_DRIVER)
    runner = FakeRunner()
    context = DriverToolContext(manager, sessions=sessions, runner=runner)
    context.open_session("https://example.com", headless=True)
    tools = build_driver_tools(manager, sessions=sessions, context=context)
    return manager, sessions, runner, context, tools


# -- real package round-trip ------------------------------------------------------


def test_builtin_package_builds_deterministically_with_repo_payload(tmp_path):
    first, first_digest = build_builtin_package(BROWSER_DRIVER, output_dir=tmp_path / "a")
    _second, second_digest = build_builtin_package(BROWSER_DRIVER, output_dir=tmp_path / "b")

    assert first_digest == second_digest  # deterministic zip: pinnable SHA-256
    with zipfile.ZipFile(first) as archive:
        names = archive.namelist()
        manifest = json.loads(archive.read("driver.json"))
    assert manifest["driver_id"] == BROWSER_DRIVER
    assert manifest["version"] == builtin_package_version(BROWSER_DRIVER)
    assert manifest["entrypoint"] == BUILTIN_PACKAGES[BROWSER_DRIVER]["entrypoint"]
    assert "helper/cdp_attach.py" in names
    assert ".." not in " ".join(names)


@pytest.mark.parametrize("driver_id", [BROWSER_DRIVER, COMPUTER_DRIVER])
def test_real_package_round_trip_install_fingerprint_tamper_drift(tmp_path, driver_id):
    manager = make_manager(tmp_path)
    package, digest = build_builtin_package(driver_id, output_dir=tmp_path / "packages")
    version = builtin_package_version(driver_id)

    state = manager.install(driver_id, package_path=package, sha256=digest, version=version)
    assert state["status"] == "installed"
    assert state["installed_version"] == version
    assert state["sha256"] == digest
    assert state["fingerprint"]
    entrypoint = (
        tmp_path / "drivers" / driver_id / BUILTIN_PACKAGES[driver_id]["entrypoint"]
    )
    assert entrypoint.is_file()

    # Fingerprint is stable across re-verification while the tree is untouched.
    assert manager.verify(driver_id)["fingerprint"] == state["fingerprint"]
    assert manager.verify(driver_id)["status"] == "installed"

    original = entrypoint.read_bytes()
    entrypoint.write_bytes(original + b"tampered")
    assert manager.verify(driver_id)["status"] == "drifted"
    entrypoint.write_bytes(original)
    assert manager.verify(driver_id)["status"] == "installed"
    manager.close()


# -- Work Agent tool gating --------------------------------------------------------


def test_driver_tools_only_appear_when_driver_installed_and_verified(tmp_path):
    manager = make_manager(tmp_path)
    sessions = make_sessions(tmp_path, manager)

    assert build_driver_tools(manager, sessions=sessions, runner=FakeRunner()) == []

    install_builtin(manager, tmp_path, BROWSER_DRIVER)
    install_builtin(manager, tmp_path, COMPUTER_DRIVER)
    tools = build_driver_tools(manager, sessions=sessions, runner=FakeRunner())
    names = [tool.name for tool in tools]
    assert names == [
        "open_browser_session",
        "resume_browser_session",
        "browser_observe",
        "browser_navigate",
        "browser_act",
        "computer_observe",
        "computer_act",
    ]

    # Risk/interaction metadata: read-only observe stays approval-free, sensitive
    # acts always go through the broker, and act is marked sensitive.
    by_name = {tool.name: tool for tool in tools}
    assert resolve_tool_risk(by_name["browser_observe"]).approval == "never"
    assert resolve_tool_risk(by_name["computer_observe"]).approval == "never"
    for name in ("browser_act", "computer_act"):
        risk = resolve_tool_risk(by_name[name])
        assert risk.approval == "always"
        assert risk.external_side_effect is True
        spec = get_interaction_spec(by_name[name])
        assert spec.kind == "act" and spec.sensitive is True
    assert get_interaction_spec(by_name["browser_observe"]).kind == "observe"
    assert get_interaction_spec(by_name["browser_navigate"]).kind == "navigate"

    # Post-build drift removes the tools on the next assembly.
    entrypoint = tmp_path / "drivers" / BROWSER_DRIVER / "helper" / "cdp_attach.py"
    original = entrypoint.read_bytes()
    entrypoint.write_bytes(original + b"tampered")
    gated = [tool.name for tool in build_driver_tools(manager, sessions=sessions)]
    assert "browser_observe" not in gated
    assert "computer_observe" in gated
    entrypoint.write_bytes(original)
    sessions.close()
    manager.close()


def test_computer_tools_require_windows(tmp_path, monkeypatch):
    manager = make_manager(tmp_path)
    install_builtin(manager, tmp_path, COMPUTER_DRIVER)

    monkeypatch.setattr("tools.driver_tools.sys.platform", "linux")
    assert build_driver_tools(manager) == []
    monkeypatch.undo()
    names = [tool.name for tool in build_driver_tools(manager)]
    assert names == ["computer_observe", "computer_act"]
    manager.close()


def test_workspace_tools_append_driver_tools_for_work_agent(tmp_path):
    manager = make_manager(tmp_path)
    sessions = make_sessions(tmp_path, manager)
    install_builtin(manager, tmp_path, BROWSER_DRIVER)

    tools = build_workspace_tools(
        Settings(_env_file=None, agent_workspace=tmp_path),
        driver_manager=manager,
        interaction_sessions=sessions,
    )
    names = [tool.name for tool in tools]
    assert names[:4] == [
        "list_workspace_files",
        "read_workspace_file",
        "write_workspace_file",
        "delete_workspace_path",
    ]
    assert "browser_observe" in names
    assert "browser_act" in names
    assert "computer_observe" not in names  # computer driver not installed here
    sessions.close()
    manager.close()


def test_browser_tools_fail_closed_when_driver_drifts(tmp_path):
    manager, sessions, runner, context, _tools = bound_browser_setup(tmp_path)
    assert runner.calls and runner.calls[0][2] == "launch"

    entrypoint = tmp_path / "drivers" / BROWSER_DRIVER / "helper" / "cdp_attach.py"
    original = entrypoint.read_bytes()
    entrypoint.write_bytes(original + b"tampered")
    with pytest.raises(DriverToolError, match="driver_drifted"):
        context.run_helper(BROWSER_DRIVER, "observe", "--profile", "x")
    entrypoint.write_bytes(original)
    sessions.close()
    manager.close()


# -- session binding / resume wiring -----------------------------------------------


def test_open_session_binds_tools_and_launches_backend(tmp_path):
    manager = make_manager(tmp_path)
    sessions = make_sessions(tmp_path, manager)
    install_builtin(manager, tmp_path, BROWSER_DRIVER)
    runner = FakeRunner()
    context = DriverToolContext(manager, sessions=sessions, runner=runner)

    result = context.open_session("https://example.com/app?q=1", headless=True)

    assert result["origin"] == "https://example.com"
    assert result["observation_required"] is True
    assert result["backend"]["browser"] == "msedge.exe"
    binding = context.binding
    assert binding is not None
    assert binding.session_id == result["session_id"]
    launch_argv = runner.calls[0]
    assert str(tmp_path / "profiles" / binding.profile_ref) in launch_argv
    # The session is persisted with restricted metadata only.
    persisted = sessions.get_session(binding.session_id)
    assert persisted["status"] == "active"
    assert "local_path" not in json.dumps(persisted)
    sessions.close()
    manager.close()


def test_resume_wires_tools_into_the_fresh_run(tmp_path):
    manager = make_manager(tmp_path)
    sessions = make_sessions(tmp_path, manager)
    install_builtin(manager, tmp_path, BROWSER_DRIVER)
    evidence = InteractionEvidenceStore(tmp_path / "evidence.sqlite")
    session = sessions.create_session(
        surface="browser",
        driver_id=BROWSER_DRIVER,
        origin="https://example.com",
        thread_id="thread-a",
    )
    old_run = "run-before-restart"
    evidence.record(
        run_id=old_run,
        tool_call_id="observe-1",
        tool_name="browser_observe",
        spec=InteractionSpec("browser", "observe", "browser_observe"),
        arguments={},
        result={"output": "page"},
        success=True,
        approval="not_required",
        action_id=None,
        observation_id_before=None,
    )
    runner = FakeRunner()
    context = DriverToolContext(manager, sessions=sessions, runner=runner)

    resumed = context.resume(session["session_id"], "https://example.com", headless=True)

    binding = context.binding
    assert binding is not None
    assert binding.run_id == resumed["run_id"] != old_run
    assert resumed["observation_required"] is True
    assert resumed["evidence_carried_over"] is False
    assert resumed["resumed"] is True
    assert resumed["backend"]["port"] == 49222
    # The launch targeted the resumed session's own profile.
    launch_argv = runner.calls[0]
    assert str(tmp_path / "profiles" / binding.profile_ref) in launch_argv

    # Tools assembled on the resumed context act on the bound session profile.
    tools = build_driver_tools(manager, sessions=sessions, context=context)
    observe = next(tool for tool in tools if tool.name == "browser_observe")
    payload = observe.func()
    assert payload["origin"] == "https://example.com"
    assert payload["driver_version"] == builtin_package_version(BROWSER_DRIVER)
    observe_argv = runner.calls[-1]
    assert observe_argv[2] == "observe"
    assert str(tmp_path / "profiles" / binding.profile_ref) in observe_argv

    # Stale evidence cannot authorize an act in the resumed run.
    assert evidence.latest_observation(binding.run_id, "browser") is None
    assert evidence.latest_observation(old_run, "browser") is not None
    evidence.close()
    sessions.close()
    manager.close()


def test_unbound_browser_tools_and_cross_origin_navigate_are_refused(tmp_path):
    manager = make_manager(tmp_path)
    sessions = make_sessions(tmp_path, manager)
    install_builtin(manager, tmp_path, BROWSER_DRIVER)

    # A freshly assembled tool set has no binding until open/resume runs.
    unbound = build_driver_tools(manager, sessions=sessions, runner=FakeRunner())
    observe = next(tool for tool in unbound if tool.name == "browser_observe")
    with pytest.raises(DriverToolError, match="no_active_session"):
        observe.func()

    # Cross-origin navigation through a bound context is refused before launch.
    _m, _s, runner, _context, tools = bound_browser_setup(tmp_path)
    navigate = next(tool for tool in tools if tool.name == "browser_navigate")
    with pytest.raises(DriverToolError, match="origin_mismatch"):
        navigate.func(url="https://evil.test/other")
    calls_before = len(runner.calls)
    payload = navigate.func(url="https://example.com/other")
    assert payload["origin"] == "https://example.com"
    assert len(runner.calls) == calls_before + 1
    sessions.close()
    manager.close()


# -- agent-loop invariants -----------------------------------------------------------


def test_browser_act_without_same_run_observe_is_refused(tmp_path):
    evidence = InteractionEvidenceStore(tmp_path / "evidence.sqlite")
    manager, sessions, runner, _context, tools = bound_browser_setup(tmp_path)
    agent = WorkAgent(
        fake_model([("browser_act", {"action": "click", "selector": "#go"})]),
        "local",
        tools=tools,
    )
    agent.interaction_evidence = evidence

    result = agent.run("点击 go", "coding", run_id="run-no-observe")

    trace = result["tool_trace"][0]
    assert trace["policy_decision"] == "interaction_observation_required"
    assert trace["success"] is False
    # The helper was never invoked for the blocked act (only the setup launch ran).
    assert [call[2] for call in runner.calls] == ["launch"]
    receipts = evidence.list(run_id="run-no-observe")
    assert receipts[0]["status"] == "failed"
    sessions.close()
    manager.close()
    evidence.close()


def test_browser_act_after_observe_uses_approval_broker(tmp_path):
    evidence = InteractionEvidenceStore(tmp_path / "evidence.sqlite")
    manager, sessions, _runner, _context, tools = bound_browser_setup(tmp_path)
    script = [
        ("browser_observe", {}),
        ("browser_act", {"action": "click", "selector": "#go"}),
    ]
    agent = WorkAgent(fake_model(script), "local", tools=tools)
    agent.interaction_evidence = evidence
    broker = ApprovalBroker(timeout_seconds=5)
    events = []

    def approve(event):
        events.append(event)
        if event["type"] == "approval_required":
            broker.resolve(event["approval_id"], True)

    result = agent.run(
        "观察页面然后点击 go",
        "coding",
        run_id="run-approved",
        approval_broker=broker,
        progress_callback=approve,
    )

    traces = result["tool_trace"]
    assert [trace["approval"] for trace in traces] == ["not_required", "approved"]
    assert traces[1]["success"] is True
    receipts = evidence.list(run_id="run-approved")
    assert [item["kind"] for item in receipts] == ["observe", "act"]
    assert receipts[1]["observation_id_before"] == receipts[0]["evidence_id"]
    # Evidence keeps hashes, not content.
    assert "deadbeef" not in str(receipts)
    sessions.close()
    manager.close()
    evidence.close()

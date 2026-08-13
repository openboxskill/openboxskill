import asyncio
import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import main
from config.settings import Settings
from core.approval import ApprovalBroker, ApprovalRequest


def test_windowed_web_mode_starts_without_stdout(monkeypatch):
    calls = []
    fake_uvicorn = SimpleNamespace(
        run=lambda *args, **kwargs: calls.append((args, kwargs))
    )
    monkeypatch.setitem(sys.modules, "uvicorn", fake_uvicorn)
    monkeypatch.setattr(sys, "argv", ["main.py", "--web"])
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    monkeypatch.setattr(
        main,
        "get_settings",
        lambda: Settings(
            _env_file=None,
            llm_provider="local",
            memory_backend="local",
            web_host="127.0.0.1",
            web_port=8000,
        ),
    )

    main.main()

    assert sys.stdout is not None
    assert sys.stderr is not None
    assert len(calls) == 1
    assert calls[0][0][0].title == "Bigbox AI Console"
    assert calls[0][1] == {
        "host": "127.0.0.1",
        "port": 8000,
        "reload": False,
        "access_log": False,
    }


def test_packaged_import_loads_workspace_env_after_chdir(tmp_path):
    workspace = tmp_path / "Bigbox"
    release = workspace / "release" / "Bigbox-AI-Agent-0.7.0"
    release.mkdir(parents=True)
    (workspace / "pyproject.toml").write_text("", encoding="utf-8")
    (workspace / "main.py").write_text("", encoding="utf-8")
    (workspace / "memory").mkdir()
    (workspace / ".env").write_text(
        "LLM_PROVIDER=qwen\nQWEN_API_KEY=test-packaged-key\n",
        encoding="utf-8",
    )
    project_root = Path(__file__).resolve().parents[1]
    script = """
import sys
from pathlib import Path

sys.frozen = True
sys.executable = str(Path.cwd() / "Bigbox-AI-Agent-0.7.0.exe")

import main

workspace = main.prepare_packaged_workspace()
settings = main.get_settings()
print(
    f"PACKAGED={workspace}|{settings.llm_provider}|"
    f"{settings.active_provider}|{bool(settings.qwen_api_key)}"
)
"""
    env = os.environ.copy()
    env.pop("LLM_PROVIDER", None)
    env.pop("QWEN_API_KEY", None)
    env["PYTHONPATH"] = os.pathsep.join(
        filter(None, [str(project_root), env.get("PYTHONPATH")])
    )

    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=release,
        env=env,
        text=True,
        capture_output=True,
        check=False,
        timeout=30,
    )

    assert result.returncode == 0, result.stderr
    assert f"PACKAGED={workspace}|qwen|qwen|True" in result.stdout


def test_cli_approval_prompt_defaults_to_deny(monkeypatch):
    broker = ApprovalBroker(timeout_seconds=1)
    now = time.time()
    request = ApprovalRequest(
        approval_id="approval-cli-1",
        run_id="run-cli",
        tool_call_id="tool-cli",
        tool_name="run_project_command",
        risk_level="execute",
        summary="运行测试命令",
        arguments_preview={"program": "python"},
        created_at=now,
        expires_at=now + 1,
    )
    monkeypatch.setattr("builtins.input", lambda _prompt: "")

    decision = broker.request(
        request,
        notify=main.cli_approval_callback(broker),
    )

    assert decision == "denied"


def test_run_once_reports_auto_denied_high_risk_operation():
    class FakeRuntime:
        def invoke(self, _user_input, **kwargs):
            self.kwargs = kwargs
            return {
                "manager_result": {"status": "ok"},
                "task_type": "coding",
                "selected_agent": "work_agent",
                "route_reason": "test",
                "final_result": {
                    "status": "success",
                    "result": "未执行",
                    "tool_trace": [
                        {
                            "name": "run_project_command",
                            "approval": "denied",
                        }
                    ],
                },
            }

    runtime = FakeRuntime()
    broker = ApprovalBroker(mode="auto_deny")

    result = main.run_once(
        "执行命令",
        runtime,
        approval_broker=broker,
    )

    assert runtime.kwargs["approval_broker"] is broker
    assert "桌面端批准" in result["approval_notice"]


def test_automation_worker_starts_no_polling_workers_and_shuts_down(monkeypatch):
    events = []

    class Store:
        def __init__(self, path):
            events.append(("profiles", path.name))

    class Container:
        def __init__(self, settings, registry, **kwargs):
            assert kwargs["project_profiles"] is not None
            assert kwargs["guidance_loader"] is not None
            self.automation_scheduler = SimpleNamespace(
                run_due=lambda: async_value(events, 2)
            )
            self.goal_continuation_worker = SimpleNamespace(
                run_due=lambda: async_value(events, 1)
            )

        async def start(self, *, background_workers=True):
            events.append(("start", background_workers))

        async def shutdown(self):
            events.append(("shutdown", True))

    async def async_value(target, value):
        target.append(("run_due", value))
        return value

    monkeypatch.setattr("core.project_profiles.ProjectProfileStore", Store)
    monkeypatch.setattr("web.runtime.RuntimeContainer", Container)

    count = asyncio.run(
        main.run_automation_worker(
            Settings(
                _env_file=None,
                llm_provider="local",
                memory_backend="local",
                bigbox_memory_dir=Path("worker-data"),
            )
        )
    )

    assert count == 3
    assert ("start", False) in events
    assert ("run_due", 2) in events
    assert ("run_due", 1) in events
    assert events[-1] == ("shutdown", True)


def _worker_settings(tmp_path):
    return Settings(
        _env_file=None,
        llm_provider="local",
        memory_backend="local",
        bigbox_memory_dir=tmp_path,
    )


def test_automation_worker_claims_goal_continuations(monkeypatch, tmp_path):
    from core.goals import GoalStore
    from core.graph import AgentGraph

    invoked = []

    async def fake_ainvoke(self, prompt, *, thread_id, incoming_messages,
                           run_id, approval_broker, **_kwargs):
        invoked.append((incoming_messages[0], approval_broker.mode))
        self.goal_store.record_audit(
            thread_id,
            run_id=run_id,
            decision="continue",
            reason="more work",
            progress_sha256="worker-round-1",
            evidence=[],
            continuation_delay_seconds=60,
        )
        return {"final_result": {"status": "incomplete"}}

    class FakeWake:
        def __init__(self, *_args, **_kwargs):
            self.reconciled = []

        def reconcile(self, next_wake_at=None):
            self.reconciled.append(next_wake_at)
            return {"enabled": False}

    monkeypatch.setattr(AgentGraph, "ainvoke", fake_ainvoke)
    monkeypatch.setattr("core.automation_wake.WindowsAutomationWake", FakeWake)

    settings = _worker_settings(tmp_path)
    store = GoalStore(settings.bigbox_memory_dir / "goals.sqlite")
    store.create("worker-thread", "durable objective", initial_delay_seconds=0)
    store.close()

    count = asyncio.run(main.run_automation_worker(settings))

    assert count == 1
    assert invoked[0][0]["goal_continuation"] is True
    assert invoked[0][0]["goal_id"].startswith("goal_")
    assert invoked[0][1] == "auto_deny"
    store = GoalStore(settings.bigbox_memory_dir / "goals.sqlite")
    current = store.current("worker-thread")
    store.close()
    assert current["continuation_status"] == "queued"
    assert current["continuation_round"] == 1


def test_automation_worker_exits_silently_when_desktop_holds_mutex(monkeypatch, tmp_path):
    import desktop

    monkeypatch.setattr(sys, "argv", ["main.py", "--automation-worker"])
    monkeypatch.setattr(main, "get_settings", lambda: _worker_settings(tmp_path))
    monkeypatch.setattr(desktop, "acquire_background_instance", lambda: False)

    def forbidden(_settings):
        raise AssertionError("worker must not start while desktop owns the mutex")

    monkeypatch.setattr(main, "run_automation_worker", forbidden)

    main.main()  # returns without running due work or touching any window


def test_automation_worker_runs_when_mutex_acquired(monkeypatch, tmp_path):
    import desktop

    ran = []
    monkeypatch.setattr(sys, "argv", ["main.py", "--automation-worker"])
    monkeypatch.setattr(main, "get_settings", lambda: _worker_settings(tmp_path))
    monkeypatch.setattr(desktop, "acquire_background_instance", lambda: True)

    async def fake_worker(_settings):
        ran.append(True)
        return 0

    monkeypatch.setattr(main, "run_automation_worker", fake_worker)

    main.main()

    assert ran == [True]

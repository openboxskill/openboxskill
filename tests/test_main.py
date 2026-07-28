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

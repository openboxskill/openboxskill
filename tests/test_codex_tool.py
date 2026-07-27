import subprocess
from pathlib import Path

import pytest

from tools.codex_tool import CodexTool


def test_codex_prefers_desktop_runtime_over_path(monkeypatch, tmp_path):
    home = tmp_path / "home"
    desktop_codex = (
        home / ".codex" / "plugins" / ".plugin-appserver" / "codex.exe"
    )
    desktop_codex.parent.mkdir(parents=True)
    desktop_codex.write_bytes(b"exe")
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.setattr(
        "tools.codex_tool.shutil.which",
        lambda _name: str(tmp_path / "old-codex.cmd"),
    )

    assert CodexTool.resolve_executable() == desktop_codex.resolve()


def test_codex_uses_authorized_working_directory(monkeypatch, tmp_path):
    workspace = tmp_path / "bigbox"
    target = tmp_path / "project"
    workspace.mkdir()
    target.mkdir()
    captured = {}

    class FakeProcess:
        returncode = 0

        def communicate(self, timeout=None):
            return (
                (
                    '{"type":"item.completed","item":{"type":"agent_message",'
                    '"text":"done"}}\n'
                    '{"type":"turn.completed","usage":{"input_tokens":1}}\n'
                ),
                "",
            )

    def fake_popen(command, **kwargs):
        captured["command"] = command
        captured["cwd"] = kwargs["cwd"]
        captured["stdin"] = kwargs["stdin"]
        captured["creationflags"] = kwargs.get("creationflags")
        return FakeProcess()

    monkeypatch.setattr("tools.codex_tool.subprocess.Popen", fake_popen)
    (tmp_path / "codex.exe").write_bytes(b"exe")
    tool = CodexTool(
        workspace,
        allowed_roots=[tmp_path],
        executable=tmp_path / "codex.exe",
    )

    result = tool.execute("inspect", working_directory=str(target))

    assert captured["cwd"] == target
    assert captured["stdin"] is not None
    assert captured["creationflags"] == subprocess.CREATE_NO_WINDOW
    assert captured["command"][captured["command"].index("--cd") + 1] == str(target)
    assert '"result": "done"' in result


def test_codex_nonzero_exit_is_a_tool_failure(monkeypatch, tmp_path):
    workspace = tmp_path / "project"
    executable = tmp_path / "codex.exe"
    workspace.mkdir()
    executable.write_bytes(b"exe")

    class FailedProcess:
        returncode = 1

        def communicate(self, timeout=None):
            return ('{"type":"turn.failed"}', "model unavailable")

    monkeypatch.setattr(
        "tools.codex_tool.subprocess.Popen",
        lambda *_args, **_kwargs: FailedProcess(),
    )
    tool = CodexTool(workspace, executable=executable)

    with pytest.raises(RuntimeError, match="Codex exited with code 1"):
        tool.execute("inspect")


def test_codex_rejects_unauthorized_working_directory(tmp_path):
    workspace = tmp_path / "workspace"
    outside = tmp_path / "outside"
    executable = tmp_path / "codex.exe"
    workspace.mkdir()
    outside.mkdir()
    executable.write_bytes(b"exe")
    tool = CodexTool(workspace, executable=executable)

    with pytest.raises(PermissionError):
        tool.execute("inspect", working_directory=str(outside))

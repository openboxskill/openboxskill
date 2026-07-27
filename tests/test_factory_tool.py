import json
import subprocess
from types import SimpleNamespace

from tools.factory_tool import FactoryDroidTool


def test_factory_droid_parses_structured_result(monkeypatch, tmp_path):
    captured = {}

    def fake_run(command, **kwargs):
        captured["command"] = command
        captured["env"] = kwargs["env"]
        captured["creationflags"] = kwargs.get("creationflags")
        return SimpleNamespace(
            returncode=0,
            stdout=json.dumps(
                {
                    "result": "done",
                    "session_id": "factory-session",
                    "duration_ms": 123,
                }
            ),
            stderr="",
        )

    monkeypatch.setattr("tools.factory_tool.shutil.which", lambda name: "droid")
    monkeypatch.setattr("tools.factory_tool.subprocess.run", fake_run)
    tool = FactoryDroidTool(tmp_path, api_key="test-key", autonomy="low")

    result = json.loads(tool.execute("inspect project"))

    assert result["result"] == "done"
    assert result["session_id"] == "factory-session"
    assert "--skip-permissions-unsafe" not in captured["command"]
    assert captured["env"]["FACTORY_API_KEY"] == "test-key"
    assert captured["creationflags"] == subprocess.CREATE_NO_WINDOW


def test_factory_droid_rejects_high_autonomy(monkeypatch, tmp_path):
    monkeypatch.setattr("tools.factory_tool.shutil.which", lambda name: "droid")

    try:
        FactoryDroidTool(tmp_path, autonomy="high")
    except ValueError as exc:
        assert "low or medium" in str(exc)
    else:
        raise AssertionError("high autonomy should be rejected")

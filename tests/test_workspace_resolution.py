from pathlib import Path

from config.settings import Settings
from tools.defaults import build_workspace_tools


def _make_source_root(root: Path) -> None:
    (root / "main.py").write_text("# main", encoding="utf-8")
    (root / "pyproject.toml").write_text("[project]", encoding="utf-8")
    for directory in ("web", "memory", "config"):
        (root / directory).mkdir()
    (root / "web" / "app.py").write_text("# app", encoding="utf-8")


def test_default_workspace_walks_up_from_packaged_release(monkeypatch, tmp_path):
    _make_source_root(tmp_path)
    release = tmp_path / "release" / "Bigbox-AI-Agent-v0.2.0"
    release.mkdir(parents=True)
    monkeypatch.chdir(release)

    settings = Settings(_env_file=None, agent_workspace=Path("."))

    assert settings.resolved_agent_workspace == tmp_path.resolve()


def test_explicit_workspace_takes_priority(monkeypatch, tmp_path):
    source = tmp_path / "source"
    explicit = tmp_path / "explicit"
    source.mkdir()
    explicit.mkdir()
    _make_source_root(source)
    release = source / "release" / "Bigbox-AI-Agent-v0.2.0"
    release.mkdir(parents=True)
    monkeypatch.chdir(release)

    settings = Settings(_env_file=None, agent_workspace=explicit)

    assert settings.resolved_agent_workspace == explicit.resolve()


def test_workspace_tools_use_resolved_source_root(monkeypatch, tmp_path):
    _make_source_root(tmp_path)
    release = tmp_path / "release" / "Bigbox-AI-Agent-v0.2.0"
    release.mkdir(parents=True)
    monkeypatch.chdir(release)
    settings = Settings(
        _env_file=None,
        agent_workspace=Path("."),
        enable_codex_tool=False,
        enable_factory_tool=False,
        enable_kimi_tool=False,
        enable_cursor_cloud_tool=False,
    )
    tools = {tool.name: tool for tool in build_workspace_tools(settings)}

    files = tools["list_workspace_files"].invoke({"relative_path": "."})

    assert str((tmp_path / "main.py").resolve()) in files
    assert str((tmp_path / "web" / "app.py").resolve()) in files
    assert tools["read_workspace_file"].invoke({"relative_path": "main.py"}) == "# main"

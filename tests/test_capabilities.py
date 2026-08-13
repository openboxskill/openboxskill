import sys
from pathlib import Path

import pytest

from capabilities.manager import CapabilityManager


def _skill(root: Path) -> Path:
    folder = root / "demo-skill"
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(
        "---\nname: Demo Skill\ndescription: A useful demo\nversion: 1.2.3\n---\n",
        encoding="utf-8",
    )
    return folder


def test_discovers_and_persists_skill_toggle(tmp_path: Path):
    root = tmp_path / "skills"
    _skill(root)
    manager = CapabilityManager(tmp_path / "config.json", skill_roots=[root])

    skill = manager.snapshot()["skills"][0]
    updated = manager.set_skill_enabled(skill["id"], False)

    assert skill["name"] == "Demo Skill"
    assert updated["enabled"] is False
    assert manager.snapshot()["skills"][0]["enabled"] is False
    assert manager.enabled_skills() == []


def test_default_roots_discover_cursor_skills(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    home = tmp_path / "home"
    skill = home / ".cursor" / "skills" / "fetch-wechat-article"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        "---\n"
        "name: fetch-wechat-article\n"
        "description: Fetch WeChat public account articles\n"
        "---\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))

    manager = CapabilityManager(
        tmp_path / "capabilities.json",
        runtime_workspace=tmp_path,
    )

    discovered = manager.snapshot()["skills"]

    assert [item["name"] for item in discovered] == ["fetch-wechat-article"]
    assert discovered[0]["path"] == str(skill.resolve())


def test_mcp_crud_masks_environment_and_creates_backup(tmp_path: Path):
    manager = CapabilityManager(tmp_path / "config.json", skill_roots=[])
    created = manager.add_mcp_server(
        {
            "name": "Local Files",
            "transport": "stdio",
            "command": "python",
            "args": ["server.py"],
            "environment": {"TOKEN": "secret"},
            "enabled": True,
        }
    )
    assert created["environment_keys"] == ["TOKEN"]
    assert "secret" not in str(created)

    updated = manager.update_mcp_server(created["id"], {"name": "Files"})
    assert updated["name"] == "Files"
    assert updated["environment_keys"] == ["TOKEN"]
    assert (tmp_path / "config.json.bak").exists()

    manager.delete_mcp_server(created["id"])
    assert manager.snapshot()["mcp_servers"] == []


def test_stdio_connection_check_performs_real_mcp_handshake(tmp_path: Path):
    manager = CapabilityManager(tmp_path / "config.json", skill_roots=[])
    server = Path(__file__).parent / "fixtures" / "mcp_stdio_server.py"
    created = manager.add_mcp_server(
        {
            "name": "Python MCP",
            "transport": "stdio",
            "command": sys.executable,
            "args": [str(server)],
        }
    )

    result = manager.test_mcp_server(created["id"])

    assert result["ok"] is True
    assert result["status"] == "灵脉畅通"
    assert "发现 5 个工具" in result["message"]


def test_rejects_invalid_mcp_config(tmp_path: Path):
    manager = CapabilityManager(tmp_path / "config.json", skill_roots=[])

    with pytest.raises(ValueError):
        manager.add_mcp_server({"name": "Broken", "transport": "http", "url": ""})

    with pytest.raises(ValueError, match="credentials"):
        manager.add_mcp_server(
            {
                "name": "Secret URL",
                "transport": "http",
                "url": "https://user:secret@example.com/mcp",
            }
        )

    with pytest.raises(ValueError, match="invalid key"):
        manager.add_mcp_server(
            {
                "name": "Bad Env",
                "transport": "stdio",
                "command": sys.executable,
                "environment": {"BAD-KEY": "secret"},
            }
        )


def test_mcp_snapshot_marks_external_and_preserves_read_only_names(tmp_path):
    manager = CapabilityManager(tmp_path / "config.json", skill_roots=[])

    created = manager.add_mcp_server(
        {
            "name": "Remote",
            "transport": "http",
            "url": "https://example.com/mcp",
            "read_only_tools": ["search"],
        }
    )

    assert created["external"] is True
    assert created["read_only_tools"] == ["search"]


def test_permission_policy_persists_authorized_roots(tmp_path: Path):
    manager = CapabilityManager(tmp_path / "config.json", skill_roots=[])
    allowed = tmp_path / "allowed"
    allowed.mkdir()

    policy = manager.update_permissions(
        {
            "roots": [str(allowed)],
            "command_mode": "full",
            "manager_access": True,
        }
    )

    assert policy["roots"] == [str(allowed.resolve())]
    assert policy["roots_source"] == "configured"
    assert manager.snapshot()["permissions"]["command_mode"] == "full"
    assert manager.snapshot()["permissions"]["execution_owner"] == "manager"


def test_fresh_permission_policy_only_authorizes_runtime_workspace(
    tmp_path: Path,
):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    manager = CapabilityManager(
        tmp_path / "config.json",
        skill_roots=[],
        runtime_workspace=workspace,
    )

    policy = manager.snapshot()["permissions"]

    assert policy["roots"] == [str(workspace.resolve())]
    assert policy["roots_source"] == "default"
    assert policy["execution_owner"] == "manager"


def test_explicit_empty_permission_roots_are_not_replaced_by_defaults(
    tmp_path: Path,
):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    manager = CapabilityManager(
        tmp_path / "config.json",
        skill_roots=[],
        runtime_workspace=workspace,
    )

    manager.update_permissions(
        {
            "roots": [],
            "command_mode": "off",
            "manager_access": False,
        }
    )
    policy = manager.snapshot()["permissions"]

    assert policy["roots"] == []
    assert policy["roots_source"] == "configured"
    assert policy["command_mode"] == "off"


def test_permission_policy_persists_work_agent_execution_owner(tmp_path: Path):
    manager = CapabilityManager(tmp_path / "config.json", skill_roots=[])

    manager.update_permissions(
        {
            "roots": [],
            "command_mode": "controlled",
            "manager_access": False,
            "execution_owner": "work",
        }
    )

    assert manager.snapshot()["permissions"]["execution_owner"] == "work"


def test_manager_execution_requires_manager_tool_access(tmp_path: Path):
    manager = CapabilityManager(tmp_path / "config.json", skill_roots=[])

    with pytest.raises(ValueError, match="requires direct tool access"):
        manager.update_permissions(
            {
                "roots": [],
                "command_mode": "controlled",
                "manager_access": False,
                "execution_owner": "manager",
            }
        )


def test_legacy_disabled_manager_policy_migrates_to_work_execution(tmp_path: Path):
    path = tmp_path / "config.json"
    path.write_text(
        '{"permissions":{"roots":[],"command_mode":"off","manager_access":false}}',
        encoding="utf-8",
    )
    manager = CapabilityManager(path, skill_roots=[])

    assert manager.snapshot()["permissions"]["execution_owner"] == "work"


def test_permission_rules_are_normalized_persisted_and_audited_without_values(
    tmp_path: Path,
):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    manager = CapabilityManager(
        tmp_path / "config.json",
        skill_roots=[],
        runtime_workspace=workspace,
    )

    policy = manager.update_permissions(
        {
            "roots": [str(workspace)],
            "command_mode": "controlled",
            "manager_access": True,
            "execution_owner": "manager",
            "denied_paths": ["./private\\**", "private/**"],
            "read_only_paths": ["docs/published/**"],
            "allowed_commands": [["python", "-m", "pytest"]],
            "denied_commands": [["python", "-m", "pytest", "private"]],
        }
    )

    assert policy["denied_paths"] == ["private/**"]
    assert policy["read_only_paths"] == ["docs/published/**"]
    assert policy["allowed_commands"] == [["python", "-m", "pytest"]]
    assert CapabilityManager(
        tmp_path / "config.json",
        skill_roots=[],
        runtime_workspace=workspace,
    ).snapshot()["permissions"] == policy
    events = manager.permission_events()
    assert events[0]["counts"]["denied_paths"] == 1
    audit = (tmp_path / "permission_events.jsonl").read_text(encoding="utf-8")
    assert "private" not in audit
    assert "pytest" not in audit


@pytest.mark.parametrize("pattern", ["../private/**", "/private/**", "C:/private/**"])
def test_permission_rules_reject_non_relative_path_patterns(
    tmp_path: Path,
    pattern: str,
):
    manager = CapabilityManager(tmp_path / "config.json", skill_roots=[])

    with pytest.raises(ValueError, match="Invalid relative path"):
        manager.update_permissions(
            {
                "roots": [],
                "command_mode": "off",
                "manager_access": True,
                "denied_paths": [pattern],
            }
        )


def test_permission_rules_reject_sensitive_command_tokens(tmp_path: Path):
    manager = CapabilityManager(tmp_path / "config.json", skill_roots=[])

    with pytest.raises(ValueError, match="sensitive"):
        manager.update_permissions(
            {
                "roots": [],
                "command_mode": "controlled",
                "manager_access": True,
                "allowed_commands": [["curl", "Authorization: Bearer secret-value"]],
            }
        )


def test_malformed_persisted_permission_rules_fail_closed(tmp_path: Path):
    path = tmp_path / "config.json"
    path.write_text(
        '{"permissions":{"roots":[],"command_mode":"controlled",'
        '"manager_access":true,"denied_paths":["../escape"]}}',
        encoding="utf-8",
    )
    manager = CapabilityManager(path, skill_roots=[])

    assert manager.snapshot()["permissions"]["rules_status"] == "invalid_blocked"

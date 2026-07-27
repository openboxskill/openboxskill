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


def test_stdio_connection_check_uses_command_availability(tmp_path: Path):
    manager = CapabilityManager(tmp_path / "config.json", skill_roots=[])
    created = manager.add_mcp_server(
        {"name": "Python MCP", "transport": "stdio", "command": "python"}
    )

    result = manager.test_mcp_server(created["id"])

    assert result["ok"] is True
    assert result["status"] == "灵脉畅通"


def test_rejects_invalid_mcp_config(tmp_path: Path):
    manager = CapabilityManager(tmp_path / "config.json", skill_roots=[])

    with pytest.raises(ValueError):
        manager.add_mcp_server({"name": "Broken", "transport": "http", "url": ""})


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
    assert manager.snapshot()["permissions"]["command_mode"] == "full"

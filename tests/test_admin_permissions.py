"""Managed permissions are read-only and can only narrow user authority."""

from __future__ import annotations

import json

import pytest

from capabilities.manager import CapabilityManager
from capabilities.permission_rules import PermissionRuleDenied
from capabilities.task_permissions import GlobalPermissionGuard
from config.settings import Settings
from tools.defaults import build_workspace_tools


def _manager(tmp_path, policy):
    managed = tmp_path / "managed-permissions.json"
    managed.write_text(json.dumps(policy), encoding="utf-8")
    return CapabilityManager(
        tmp_path / "capabilities.json",
        runtime_workspace=tmp_path,
        skill_roots=[],
        plugin_roots=[],
        admin_policy_path=managed,
    )


def test_managed_policy_intersects_every_expandable_user_field(tmp_path):
    project = tmp_path / "project"
    child = project / "restricted"
    project.mkdir()
    child.mkdir()
    manager = _manager(
        tmp_path,
        {
            "allowed_roots": [str(child)],
            "denied_paths": ["**/*.key"],
            "read_only_paths": ["docs/**"],
            "allowed_commands": [["git", "status"]],
            "denied_commands": [["git", "push"]],
            "max_command_mode": "controlled",
            "manager_access_allowed": False,
            "forced_execution_owner": "work",
        },
    )

    effective = manager.update_permissions(
        {
            "roots": [str(project)],
            "command_mode": "full",
            "manager_access": True,
            "execution_owner": "manager",
            "denied_paths": ["build/**"],
            "read_only_paths": [],
            "allowed_commands": [["git"]],
            "denied_commands": [["rm"]],
        }
    )

    assert effective["roots"] == [str(child.resolve())]
    assert effective["command_mode"] == "controlled"
    assert effective["manager_access"] is False
    assert effective["execution_owner"] == "work"
    assert effective["allowed_commands"] == [["git", "status"]]
    assert effective["denied_commands"] == [["rm"], ["git", "push"]]
    assert effective["admin_policy"]["status"] == "active"
    assert effective["admin_policy"]["roots_restricted"] is True


def test_user_updates_cannot_relax_managed_command_shutdown(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    manager = _manager(
        tmp_path,
        {"max_command_mode": "off", "manager_access_allowed": False},
    )

    effective = manager.update_permissions(
        {
            "roots": [str(root)],
            "command_mode": "full",
            "manager_access": True,
            "execution_owner": "manager",
        }
    )

    assert effective["roots"] == [str(root.resolve())]
    assert effective["command_mode"] == "off"
    assert effective["manager_access"] is False
    assert effective["admin_policy"]["roots_restricted"] is False


def test_missing_managed_file_fails_closed_for_delegation_and_files(tmp_path):
    manager = CapabilityManager(
        tmp_path / "capabilities.json",
        runtime_workspace=tmp_path,
        skill_roots=[],
        plugin_roots=[],
        admin_policy_path=tmp_path / "missing.json",
    )
    policy = manager.snapshot()["permissions"]
    guard = GlobalPermissionGuard(tmp_path, [], policy)

    assert policy["rules_status"] == "invalid_blocked"
    assert policy["command_mode"] == "off"
    assert policy["admin_policy"]["status"] == "invalid_blocked"
    with pytest.raises(PermissionRuleDenied):
        guard.check_tool("delegate_to_codex", {"prompt": "do work"})
    with pytest.raises(PermissionRuleDenied):
        guard.check_tool("read_workspace_file", {"relative_path": "README.md"})


def test_empty_managed_root_allowlist_is_not_refilled_by_tool_defaults(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "visible.txt").write_text("must stay blocked", encoding="utf-8")
    manager = _manager(tmp_path, {"allowed_roots": []})
    settings = Settings(
        _env_file=None,
        agent_workspace=workspace,
        bigbox_memory_dir=tmp_path / "data",
    )

    tools = build_workspace_tools(
        settings,
        capability_manager=manager,
        additional_roots=[tmp_path / "automatic-worktrees"],
    )
    names = {tool.name for tool in tools}
    read_tool = next(tool for tool in tools if tool.name == "read_workspace_file")

    assert "delegate_to_codex" not in names
    assert "commit_managed_worktree" not in names
    with pytest.raises(PermissionRuleDenied):
        read_tool.invoke({"relative_path": "visible.txt"})

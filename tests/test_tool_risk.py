"""Verify that tool risk metadata is complete, serializable, and fail-closed."""

from __future__ import annotations

import json

from langchain_core.tools import StructuredTool

from config.settings import Settings
from core.worktrees import WorktreeManager
from tools.defaults import build_agent_tools, build_workspace_tools
from tools.registry import ToolRegistry
from tools.risk import UNKNOWN_TOOL_RISK, ToolRisk, resolve_tool_risk, set_tool_risk


def _noop(value: str = "") -> str:
    """Return a harmless test value."""
    return value


def test_unannotated_tool_requires_approval():
    tool = StructuredTool.from_function(_noop)

    assert resolve_tool_risk(tool, {}) == UNKNOWN_TOOL_RISK
    assert resolve_tool_risk(tool, {}).approval == "always"


def test_registry_attaches_static_serializable_risk():
    tool = ToolRegistry().register_function(
        _noop,
        name="read_test_value",
        description="Read a test value.",
        risk=ToolRisk("read", "读取测试值", "never"),
    )

    assert resolve_tool_risk(tool, {}).level == "read"
    json.dumps(tool.metadata)


def test_dynamic_risk_is_not_stored_as_callable():
    tool = StructuredTool.from_function(_noop)
    set_tool_risk(
        tool,
        lambda arguments: ToolRisk(
            "write" if arguments.get("value") else "read",
            "动态测试风险",
            "always",
        ),
    )

    assert resolve_tool_risk(tool, {"value": ""}).level == "read"
    assert resolve_tool_risk(tool, {"value": "changed"}).level == "write"
    serialized = json.dumps(tool.metadata)
    assert "dynamic" in serialized


def test_dynamic_resolver_failure_requires_approval():
    def broken_resolver(_arguments):
        raise RuntimeError("resolver failed")

    tool = StructuredTool.from_function(_noop)
    set_tool_risk(tool, broken_resolver)

    assert resolve_tool_risk(tool, {}) == UNKNOWN_TOOL_RISK


def test_corrupted_metadata_requires_approval():
    tool = StructuredTool.from_function(_noop)
    tool.metadata = {
        "bigbox_risk": {
            "level": "safe",
            "summary": "invalid",
            "approval": "never",
        }
    }

    assert resolve_tool_risk(tool, {}) == UNKNOWN_TOOL_RISK


def test_kimi_risk_switches_on_allow_edits(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "tools.defaults.KimiCodeTool.is_available",
        staticmethod(lambda: True),
    )
    monkeypatch.setattr(
        "tools.defaults.KimiCodeTool.__init__",
        lambda self, workspace, model=None: None,
    )
    tools = {
        tool.name: tool
        for tool in build_workspace_tools(
            Settings(
                _env_file=None,
                agent_workspace=tmp_path,
                enable_codex_tool=False,
                enable_factory_tool=False,
                enable_kimi_tool=True,
                enable_cursor_cloud_tool=False,
            )
        )
    }
    kimi = tools["delegate_to_kimi_code"]

    assert resolve_tool_risk(kimi, {}).level == "execute"
    assert resolve_tool_risk(kimi, {"allow_edits": False}).approval == "conditional"
    assert resolve_tool_risk(kimi, {"allow_edits": True}).level == "destructive"
    assert resolve_tool_risk(kimi, {"allow_edits": "unexpected"}).approval == "always"


def test_command_mode_changes_risk(monkeypatch, tmp_path):
    class FakeCapabilityManager:
        command_mode = "controlled"

        def snapshot(self):
            return {
                "permissions": {
                    "roots": [],
                    "command_mode": self.command_mode,
                }
            }

    monkeypatch.setattr("tools.defaults.CapabilityManager", FakeCapabilityManager)
    settings = Settings(
        _env_file=None,
        agent_workspace=tmp_path,
        enable_codex_tool=False,
        enable_factory_tool=False,
        enable_kimi_tool=False,
        enable_cursor_cloud_tool=False,
    )

    controlled = {
        tool.name: tool for tool in build_workspace_tools(settings)
    }
    FakeCapabilityManager.command_mode = "full"
    full = {tool.name: tool for tool in build_workspace_tools(settings)}

    assert resolve_tool_risk(controlled["run_project_command"], {}).level == "execute"
    assert resolve_tool_risk(full["run_project_command"], {}).level == "destructive"
    assert resolve_tool_risk(full["run_project_command"], {}).approval == "always"


def test_all_default_tools_have_explicit_serializable_risk(
    monkeypatch,
    tmp_path,
):
    for tool_class in ("CodexTool", "FactoryDroidTool", "KimiCodeTool"):
        monkeypatch.setattr(
            f"tools.defaults.{tool_class}.is_available",
            lambda: True,
        )
    monkeypatch.setattr(
        "tools.defaults.CodexTool.__init__",
        lambda self, workspace, allowed_roots=None: None,
    )
    monkeypatch.setattr(
        "tools.defaults.FactoryDroidTool.__init__",
        lambda self, workspace, api_key=None, model=None, autonomy="low": None,
    )
    monkeypatch.setattr(
        "tools.defaults.KimiCodeTool.__init__",
        lambda self, workspace, model=None: None,
    )
    tools = [
        *build_agent_tools(
            Settings(
                _env_file=None,
                n8n_webhook_url="https://example.com/webhook",
            )
        ),
        *build_workspace_tools(
            Settings(
                _env_file=None,
                agent_workspace=tmp_path,
                cursor_api_key="test-key",
            )
        ),
    ]

    assert {tool.name for tool in tools} == {
        "call_n8n_webhook",
        "delegate_to_codex",
        "delegate_to_cursor_cloud",
        "delegate_to_factory_droid",
        "delegate_to_kimi_code",
        "delete_workspace_path",
        "get_cursor_cloud_usage",
        "list_workspace_files",
        "read_web_page",
        "read_workspace_file",
        "run_project_command",
        "write_workspace_file",
    }
    for tool in tools:
        assert tool.metadata and "bigbox_risk" in tool.metadata
        json.dumps(tool.metadata)
        assert resolve_tool_risk(tool, {}) != UNKNOWN_TOOL_RISK


def test_structured_git_tools_have_action_specific_risks(tmp_path):
    manager = WorktreeManager(
        tmp_path / "managed",
        tmp_path / "worktrees.sqlite",
        allowed_project_roots=[tmp_path],
    )
    tools = {
        tool.name: tool
        for tool in build_workspace_tools(
            Settings(_env_file=None, agent_workspace=tmp_path),
            worktree_manager=manager,
        )
    }

    assert resolve_tool_risk(tools["get_managed_worktree_diff"], {}).level == "read"
    assert resolve_tool_risk(tools["stage_managed_worktree_paths"], {}).level == "write"
    assert resolve_tool_risk(tools["commit_managed_worktree"], {}).approval == "always"
    push = resolve_tool_risk(tools["push_managed_worktree"], {})
    assert push.external_side_effect is True
    assert push.approval == "always"
    manager.close()

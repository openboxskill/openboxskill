import time
from types import SimpleNamespace

from langchain_core.tools import StructuredTool

from agents.knowledge_agent import KnowledgeAgent
from core.execution import (
    build_execution_contract,
    normalize_tool_result,
)
from tools.risk import ToolRisk, set_tool_risk


def test_read_only_contract_exposes_no_side_effect_tools():
    contract = build_execution_contract(
        "审查 core/graph.py，只给发现，不修改文件",
        "coding",
    )

    assert contract.intents == ("read",)
    assert "read_workspace_file" in contract.allowed_tools
    assert "write_workspace_file" not in contract.allowed_tools
    assert "run_project_command" not in contract.allowed_tools
    assert "delete_workspace_path" not in contract.allowed_tools


def test_write_and_execute_require_separate_explicit_intent():
    write_only = build_execution_contract("修改 README", "coding")
    execute_only = build_execution_contract("运行测试", "coding")

    assert "write_workspace_file" in write_only.allowed_tools
    assert "run_project_command" not in write_only.allowed_tools
    assert "run_project_command" in execute_only.allowed_tools
    assert "write_workspace_file" not in execute_only.allowed_tools


def test_delete_grant_is_constrained_to_exact_target():
    contract = build_execution_contract("删除 `cache/old.json`", "coding")
    grant = contract.issue_grant("run-1")
    risk = ToolRisk("destructive", "删除路径", "always")

    assert grant.allows(
        run_id="run-1",
        tool_name="delete_workspace_path",
        arguments={"path": "cache/old.json"},
        risk=risk,
    ) == (True, "granted")
    assert grant.allows(
        run_id="run-1",
        tool_name="delete_workspace_path",
        arguments={"path": "cache"},
        risk=risk,
    ) == (False, "path_not_granted")


def test_grant_fails_closed_on_run_expiry_name_and_risk():
    grant = build_execution_contract("修改 README", "coding").issue_grant("run-1")

    assert grant.allows(
        run_id="other",
        tool_name="write_workspace_file",
        arguments={},
        risk=ToolRisk("write", "写入", "always"),
    )[1] == "grant_run_mismatch"
    assert grant.allows(
        run_id="run-1",
        tool_name="write_workspace_file",
        arguments={},
        risk=ToolRisk("write", "写入", "always"),
        now=time.time() + 901,
    )[1] == "grant_expired"
    assert grant.allows(
        run_id="run-1",
        tool_name="delete_workspace_path",
        arguments={},
        risk=ToolRisk("destructive", "删除", "always"),
    )[1] == "tool_not_granted"


def test_nonzero_legacy_command_result_is_failure():
    result = normalize_tool_result("exit_code=7\nboom")

    assert result.success is False
    assert result.exit_code == 7
    assert result.error == "command exited with 7"


def test_model_binding_receives_only_granted_tools():
    bound_names = []

    class Model:
        def bind_tools(self, tools):
            bound_names.extend(tool.name for tool in tools)
            return self

        def invoke(self, _messages):
            return SimpleNamespace(content="done", tool_calls=[])

    def read_value() -> str:
        """Read."""
        return "read"

    def delete_value() -> str:
        """Delete."""
        return "deleted"

    read_tool = set_tool_risk(
        StructuredTool.from_function(read_value),
        ToolRisk("read", "读取", "never"),
    )
    delete_tool = set_tool_risk(
        StructuredTool.from_function(delete_value),
        ToolRisk("destructive", "删除", "always"),
    )

    KnowledgeAgent(Model(), "qwen", tools=[read_tool, delete_tool]).run(
        "只分析，不要修改或删除",
        "analysis",
    )

    assert bound_names == ["read_value"]


def test_short_continuation_inherits_recent_explicit_user_authority():
    bound_names = []

    class Model:
        def bind_tools(self, tools):
            bound_names.extend(tool.name for tool in tools)
            return self

        def invoke(self, _messages):
            return SimpleNamespace(content="done", tool_calls=[])

    def write_value() -> str:
        """Write."""
        return "written"

    write_tool = set_tool_risk(
        StructuredTool.from_function(write_value),
        ToolRisk("write", "写入", "always"),
    )
    KnowledgeAgent(Model(), "qwen", tools=[write_tool]).run(
        "你来做啊",
        "coding",
        recent_context=[
            {"role": "user", "content": "修改 README 并保存"},
        ],
    )

    assert bound_names == ["write_value"]

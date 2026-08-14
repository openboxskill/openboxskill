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


def test_plan_mode_forces_read_only_despite_explicit_side_effect_request():
    contract = build_execution_contract(
        "修改 README，运行测试，删除 cache，然后推送并创建 PR",
        "coding",
        collaboration_mode="plan",
    )

    assert contract.collaboration_mode == "plan"
    assert contract.intents == ("read",)
    assert contract.invariants == ("read_only",)
    assert set(contract.allowed_tools).issubset(
        {
            "list_workspace_files",
            "read_workspace_file",
            "read_web_page",
            "read_tool_output",
            "get_cursor_cloud_usage",
            "get_managed_worktree_status",
            "get_managed_worktree_diff",
            "get_managed_pull_request",
            "get_managed_pull_requests",
            "plan_managed_pull_request_stack",
            "spawn_subagent",
            "send_subagent_message",
            "list_sibling_subagents",
        }
    )


def test_write_and_execute_require_separate_explicit_intent():
    write_only = build_execution_contract("修改 README", "coding")
    execute_only = build_execution_contract("运行测试", "coding")

    assert "write_workspace_file" in write_only.allowed_tools
    assert "run_project_command" not in write_only.allowed_tools
    assert "run_project_command" in execute_only.allowed_tools
    assert "write_workspace_file" not in execute_only.allowed_tools


def test_git_delivery_contract_grants_only_explicit_delivery_steps():
    commit = build_execution_contract("提交 Git 变更", "coding")
    push = build_execution_contract("推送 Git 分支", "coding")
    pull_request = build_execution_contract("创建 Pull Request", "coding")

    assert "commit_managed_worktree" in commit.allowed_tools
    assert "push_managed_worktree" not in commit.allowed_tools
    assert "push_managed_worktree" in push.allowed_tools
    assert "external" in push.intents
    assert "create_managed_pull_request" in pull_request.allowed_tools
    assert "push_managed_worktree" not in pull_request.allowed_tools

    review = build_execution_contract("查看 PR 评审和检查状态", "coding")
    update = build_execution_contract("更新 PR 标题", "coding")
    merge = build_execution_contract("合并 PR", "coding")
    collaboration = build_execution_contract("给 PR 添加评审人和标签", "coding")
    queue = build_execution_contract("把 PR 加入合并队列", "coding")
    dequeue = build_execution_contract("把 PR 移出合并队列", "coding")
    branch_update = build_execution_contract("更新 PR 分支并 rebase", "coding")
    batch_collaboration = build_execution_contract("给多个 PR 批量添加评审人和标签", "coding")
    review_thread = build_execution_contract("解决 PR 代码讨论 review thread", "coding")
    file_viewed = build_execution_contract("把 PR 文件标记看过 file viewed", "coding")
    stack_refresh = build_execution_contract("更新 PR stack 整栈", "coding")
    merge_group_retry = build_execution_contract("重跑 PR merge group 失败检查", "coding")
    assert "get_managed_pull_request" in review.allowed_tools
    assert "update_managed_pull_request" in update.allowed_tools
    assert "merge_managed_pull_request" in merge.allowed_tools
    assert "update_managed_pull_request_collaboration" in collaboration.allowed_tools
    assert "enqueue_managed_pull_request" in queue.allowed_tools
    assert "dequeue_managed_pull_request" not in queue.allowed_tools
    assert "dequeue_managed_pull_request" in dequeue.allowed_tools
    assert "enqueue_managed_pull_request" not in dequeue.allowed_tools
    assert "update_managed_pull_request_branch" in branch_update.allowed_tools
    assert "update_managed_pull_request" not in branch_update.allowed_tools
    assert "batch_update_managed_pull_request_collaboration" in batch_collaboration.allowed_tools
    assert "update_managed_pull_request_collaboration" not in batch_collaboration.allowed_tools
    assert "update_managed_pull_request_review_thread" in review_thread.allowed_tools
    assert "update_managed_pull_request_file_viewed" in file_viewed.allowed_tools
    assert "refresh_managed_pull_request_stack" in stack_refresh.allowed_tools
    assert "plan_managed_pull_request_stack" in stack_refresh.allowed_tools
    assert "retry_managed_pull_request_merge_group_failed_jobs" in merge_group_retry.allowed_tools
    assert "external" in update.intents
    assert "external" in merge.intents
    assert "external" in collaboration.intents
    assert "external" in queue.intents
    assert "external" in dequeue.intents
    assert "external" in branch_update.intents
    assert "external" in batch_collaboration.intents
    assert "external" in review_thread.intents
    assert "external" in file_viewed.intents
    assert "external" in stack_refresh.intents
    assert "external" in merge_group_retry.intents


def test_persistent_behavior_adjustment_grants_work_agent_write_tool():
    contract = build_execution_contract(
        "按照这篇文章调整一下我们的对话的AI味，还有各种输出文字都要注意",
        "coding",
    )

    assert "write" in contract.intents
    assert "write_workspace_file" in contract.allowed_tools


def test_plain_change_ui_request_grants_write_tool():
    contract = build_execution_contract(
        "把挡住会话列表的项目动作弹层改掉，前端代码在两个文件里",
        "coding",
    )

    assert "write" in contract.intents
    assert "write_workspace_file" in contract.allowed_tools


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


def test_plan_mode_model_binding_cannot_receive_write_tool():
    bound_names = []

    class Model:
        def bind_tools(self, tools):
            bound_names.extend(tool.name for tool in tools)
            return self

        def invoke(self, _messages):
            return SimpleNamespace(content="plan", tool_calls=[])

    def read_value() -> str:
        """Read."""
        return "read"

    def write_value() -> str:
        """Write."""
        return "written"

    read_tool = set_tool_risk(
        StructuredTool.from_function(read_value),
        ToolRisk("read", "读取", "never"),
    )
    write_tool = set_tool_risk(
        StructuredTool.from_function(write_value),
        ToolRisk("write", "写入", "always"),
    )

    KnowledgeAgent(Model(), "qwen", tools=[read_tool, write_tool]).run(
        "修改文件并保存",
        "coding",
        collaboration_mode="plan",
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

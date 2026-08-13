from types import SimpleNamespace

import pytest
from langchain_core.tools import StructuredTool

from agents.knowledge_agent import KnowledgeAgent
from capabilities.manager import CapabilityManager
from capabilities.permission_rules import PermissionRuleDenied, PermissionRules
from config.settings import Settings
from core.action_ledger import ActionLedger
from core.approval import ApprovalBroker
from core.worktrees import WorktreeManager
from tools.defaults import build_agent_tools, build_workspace_tools
from tools.file_tool import FileTool
from tools.risk import ToolRisk, resolve_tool_risk, set_tool_risk
from tools.workspace_tool import ProjectCommandTool


def test_default_tools_include_public_web_reader():
    tools = build_agent_tools(Settings(_env_file=None))

    assert [tool.name for tool in tools] == ["read_web_page"]


def test_n8n_tool_is_only_exposed_when_configured():
    tools = build_agent_tools(
        Settings(
            _env_file=None,
            n8n_webhook_url="https://example.com/webhook/bigbox",
        )
    )

    assert [tool.name for tool in tools] == ["read_web_page", "call_n8n_webhook"]


def test_agent_executes_model_tool_call_and_returns_final_answer():
    class BoundModel:
        def __init__(self):
            self.calls = 0

        def invoke(self, messages):
            self.calls += 1
            if self.calls == 1:
                return SimpleNamespace(
                    content="",
                    tool_calls=[
                        {
                            "id": "call-1",
                            "name": "echo_tool",
                            "args": {"text": "工具可用"},
                        }
                    ],
                )
            tool_result = __import__("json").loads(messages[-1].content)
            assert tool_result["success"] is True
            assert tool_result["output"] == "工具可用"
            return SimpleNamespace(content="我已经调用工具。", tool_calls=[])

    class FakeModel:
        def __init__(self):
            self.bound = BoundModel()

        def bind_tools(self, tools):
            assert tools[0].name == "echo_tool"
            return self.bound

    def echo_tool(text: str) -> str:
        """Return the provided text."""
        return text

    tool = set_tool_risk(
        StructuredTool.from_function(echo_tool),
        ToolRisk("read", "返回测试文本", "never"),
    )
    agent = KnowledgeAgent(FakeModel(), "qwen", tools=[tool])

    result = agent.run("调用工具", "research")

    assert result["result"] == "我已经调用工具。"
    trace = result["tool_trace"][0]
    assert trace["name"] == "echo_tool"
    assert trace["success"] is True
    assert trace["approval"] == "not_required"
    assert trace["risk_level"] == "read"
    assert trace["policy_decision"] == "granted"
    assert trace["exit_code"] is None
    assert trace["changed_paths"] == []
    assert trace["error"] is None


def test_agent_emits_value_free_task_permission_decision_before_tool_execution(
    tmp_path,
):
    executed = False
    events = []

    class BoundModel:
        def __init__(self):
            self.calls = 0

        def invoke(self, messages):
            self.calls += 1
            if self.calls == 1:
                return SimpleNamespace(
                    content="",
                    tool_calls=[
                        {
                            "id": "read-denied",
                            "name": "read_workspace_file",
                            "args": {"relative_path": "private/secret.txt"},
                        }
                    ],
                )
            assert "path_denied" in messages[-1].content
            return SimpleNamespace(content="已按任务权限拦截。", tool_calls=[])

    class FakeModel:
        def __init__(self):
            self.bound = BoundModel()

        def bind_tools(self, _tools):
            return self.bound

    def read_workspace_file(relative_path: str) -> str:
        """Read a test file."""
        nonlocal executed
        executed = True
        return relative_path

    tool = set_tool_risk(
        StructuredTool.from_function(read_workspace_file),
        ToolRisk("read", "读取测试文件", "never"),
    )
    agent = KnowledgeAgent(FakeModel(), "qwen", tools=[tool])
    agent.permission_workspace = tmp_path
    agent.permission_roots = [tmp_path]

    result = agent.run(
        "读取 private/secret.txt",
        "research",
        task_permissions={"denied_paths": ["private/**"]},
        progress_callback=events.append,
    )

    assert executed is False
    trace = result["tool_trace"][0]
    decision = trace["permission_decision"]
    assert trace["policy_decision"] == "path_denied"
    assert decision["scope"] == "task"
    assert decision["rule_sha256"]
    assert "private/**" not in str(decision)
    event = next(item for item in events if item["type"] == "permission_decision")
    assert event["code"] == "path_denied"


def test_agent_can_approve_one_exact_task_permission_exception(tmp_path):
    executed = []
    events = []

    class Model:
        def __init__(self):
            self.calls = 0

        def bind_tools(self, _tools):
            return self

        def invoke(self, _messages):
            self.calls += 1
            if self.calls == 1:
                return SimpleNamespace(
                    content="",
                    tool_calls=[
                        {
                            "id": "exception-read",
                            "name": "read_workspace_file",
                            "args": {"relative_path": "private/data.txt"},
                        }
                    ],
                )
            return SimpleNamespace(content="已按单次授权读取。", tool_calls=[])

    def read_workspace_file(relative_path: str) -> str:
        """Read a test file."""
        executed.append(relative_path)
        return relative_path

    tool = set_tool_risk(
        StructuredTool.from_function(read_workspace_file),
        ToolRisk("read", "读取测试文件", "never"),
    )
    broker = ApprovalBroker(timeout_seconds=1)

    def approve(event):
        events.append(event)
        if event["type"] == "approval_required":
            assert event["kind"] == "permission_exception"
            broker.resolve(event["approval_id"], True)

    agent = KnowledgeAgent(Model(), "qwen", tools=[tool])
    agent.permission_workspace = tmp_path
    agent.permission_roots = [tmp_path]
    result = agent.run(
        "读取受限文件",
        "research",
        run_id="permission-exception-run",
        approval_broker=broker,
        task_permissions={"denied_paths": ["private/**"]},
        progress_callback=approve,
    )

    trace = result["tool_trace"][0]
    assert executed == ["private/data.txt"]
    assert trace["success"] is True
    assert trace["approval"] == "approved"
    assert trace["policy_decision"] == "permission_exception_approved"
    assert trace["permission_exception"]["outcome"] == "exception_approved"
    assert trace["permission_events"][0]["outcome"] == "exception_approved"
    assert "private/**" not in str(trace["permission_events"])


def test_global_rule_prevents_task_exception_request(tmp_path):
    executed = False
    events = []

    class Model:
        def __init__(self):
            self.calls = 0

        def bind_tools(self, _tools):
            return self

        def invoke(self, _messages):
            self.calls += 1
            if self.calls == 1:
                return SimpleNamespace(
                    content="",
                    tool_calls=[
                        {
                            "id": "global-block",
                            "name": "read_workspace_file",
                            "args": {"relative_path": "private/data.txt"},
                        }
                    ],
                )
            return SimpleNamespace(content="全局规则拒绝。", tool_calls=[])

    def read_workspace_file(relative_path: str) -> str:
        """Read a test file."""
        nonlocal executed
        executed = True
        return relative_path

    tool = set_tool_risk(
        StructuredTool.from_function(read_workspace_file),
        ToolRisk("read", "读取测试文件", "never"),
    )
    agent = KnowledgeAgent(Model(), "qwen", tools=[tool])
    agent.permission_workspace = tmp_path
    agent.permission_roots = [tmp_path]
    agent.global_permission_policy = {"denied_paths": ["private/**"]}
    result = agent.run(
        "读取受限文件",
        "research",
        task_permissions={"denied_paths": ["private/**"]},
        progress_callback=events.append,
    )

    trace = result["tool_trace"][0]
    assert executed is False
    assert trace["permission_decision"]["scope"] == "global"
    assert [item["scope"] for item in trace["permission_events"]] == [
        "task",
        "global",
    ]
    assert not any(event["type"] == "approval_required" for event in events)


def test_permission_exception_is_the_single_approval_recorded_by_action_ledger(
    tmp_path,
):
    events = []

    class Model:
        def __init__(self):
            self.calls = 0

        def bind_tools(self, _tools):
            return self

        def invoke(self, _messages):
            self.calls += 1
            if self.calls == 1:
                return SimpleNamespace(
                    content="",
                    tool_calls=[
                        {
                            "id": "exception-write",
                            "name": "write_workspace_file",
                            "args": {
                                "relative_path": "private/data.txt",
                                "content": "changed",
                            },
                        }
                    ],
                )
            return SimpleNamespace(content="已写入。", tool_calls=[])

    def write_workspace_file(relative_path: str, content: str) -> str:
        """Write a test file."""
        return f"{relative_path}:{content}"

    tool = set_tool_risk(
        StructuredTool.from_function(write_workspace_file),
        ToolRisk("write", "修改测试文件", "conditional"),
    )
    broker = ApprovalBroker(timeout_seconds=1)

    def approve(event):
        events.append(event)
        if event["type"] == "approval_required":
            broker.resolve(event["approval_id"], True)

    ledger = ActionLedger(tmp_path / "actions.sqlite")
    agent = KnowledgeAgent(Model(), "qwen", tools=[tool])
    agent.permission_workspace = tmp_path
    agent.permission_roots = [tmp_path]
    agent.action_ledger = ledger
    try:
        result = agent.run(
            "修改受限文件",
            "coding",
            run_id="permission-ledger-run",
            approval_broker=broker,
            task_permissions={"denied_paths": ["private/**"]},
            progress_callback=approve,
        )
        trace = result["tool_trace"][0]
        record = ledger.get(trace["action_id"])
    finally:
        ledger.close()

    assert trace["success"] is True
    assert sum(event["type"] == "approval_required" for event in events) == 1
    assert record["approval_status"] == "approved"
    assert record["status"] == "succeeded"


def test_agent_projects_global_permission_rule_failures_as_structured_decisions(
    tmp_path,
):
    private = tmp_path / "private"
    private.mkdir()
    (private / "data.txt").write_text("private", encoding="utf-8")
    files = FileTool(
        tmp_path,
        permission_rules=PermissionRules(
            [tmp_path],
            denied_paths=["private/**"],
            scope="global",
        ),
    )

    class BoundModel:
        def __init__(self):
            self.calls = 0

        def invoke(self, _messages):
            self.calls += 1
            if self.calls == 1:
                return SimpleNamespace(
                    content="",
                    tool_calls=[
                        {
                            "id": "global-denied",
                            "name": "read_workspace_file",
                            "args": {"relative_path": "private/data.txt"},
                        }
                    ],
                )
            return SimpleNamespace(content="全局规则已拦截。", tool_calls=[])

    class FakeModel:
        def __init__(self):
            self.bound = BoundModel()

        def bind_tools(self, _tools):
            return self.bound

    tool = set_tool_risk(
        StructuredTool.from_function(
            files.read_text,
            name="read_workspace_file",
            description="Read a workspace file.",
        ),
        ToolRisk("read", "读取测试文件", "never"),
    )
    agent = KnowledgeAgent(FakeModel(), "qwen", tools=[tool])

    result = agent.run("读取 private/data.txt", "research")

    trace = result["tool_trace"][0]
    assert trace["policy_decision"] == "path_denied"
    assert trace["permission_decision"]["scope"] == "global"
    assert trace["permission_decision"]["rule_sha256"]
    assert "private/**" not in str(trace["permission_decision"])


def test_large_tool_result_is_truncated_before_returning_to_model():
    class BoundModel:
        def __init__(self):
            self.calls = 0

        def invoke(self, messages):
            self.calls += 1
            if self.calls == 1:
                return SimpleNamespace(
                    content="",
                    tool_calls=[
                        {"id": "large-1", "name": "large_tool", "args": {}}
                    ],
                )
            assert len(messages[-1].content) < 31_000
            assert "已截断" in messages[-1].content
            return SimpleNamespace(content="已缩小范围。", tool_calls=[])

    class FakeModel:
        def __init__(self):
            self.bound = BoundModel()

        def bind_tools(self, _tools):
            return self.bound

    def large_tool() -> str:
        """Return deliberately excessive output."""
        return "x" * 1_000_000

    tool = set_tool_risk(
        StructuredTool.from_function(large_tool),
        ToolRisk("read", "返回大段测试文本", "never"),
    )
    agent = KnowledgeAgent(
        FakeModel(),
        "qwen",
        tools=[tool],
    )

    assert agent.run("读取文件", "research")["result"] == "已缩小范围。"


def test_agent_keeps_running_beyond_four_tool_rounds():
    class BoundModel:
        def __init__(self):
            self.calls = 0

        def invoke(self, _messages):
            self.calls += 1
            if self.calls <= 6:
                return SimpleNamespace(
                    content="再读一个文件。",
                    tool_calls=[
                        {
                            "id": f"read-{self.calls}",
                            "name": "echo_tool",
                            "args": {"text": str(self.calls)},
                        }
                    ],
                )
            return SimpleNamespace(content="已经读完并形成结论。", tool_calls=[])

    class FakeModel:
        def __init__(self):
            self.bound = BoundModel()

        def bind_tools(self, _tools):
            return self.bound

    def echo_tool(text: str) -> str:
        """Return the provided text."""
        return text

    model = FakeModel()
    tool = set_tool_risk(
        StructuredTool.from_function(echo_tool),
        ToolRisk("read", "返回测试文本", "never"),
    )
    agent = KnowledgeAgent(
        model,
        "qwen",
        tools=[tool],
    )

    result = agent.run("检查完整项目", "research")

    assert result["result"] == "已经读完并形成结论。"
    assert len(result["tool_trace"]) == 6
    assert model.bound.calls == 7


def test_file_listing_is_bounded(tmp_path):
    for index in range(8):
        (tmp_path / f"{index}.txt").write_text("x", encoding="utf-8")

    result = FileTool(tmp_path).list_files(".", limit=3)

    assert len(result) == 4
    assert "结果已限制" in result[-1]


def test_file_listing_hides_protected_runtime_paths(tmp_path):
    (tmp_path / "visible.txt").write_text("ok", encoding="utf-8")
    (tmp_path / "client-secret.txt").write_text("hidden", encoding="utf-8")
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    (sessions / "thread.json").write_text("hidden", encoding="utf-8")
    inbox = tmp_path / "mempalace_inbox"
    inbox.mkdir()
    (inbox / "turn.md").write_text("hidden", encoding="utf-8")

    result = FileTool(tmp_path).list_files()

    assert result == [str(tmp_path / "visible.txt")]


def test_file_tool_blocks_common_credential_and_private_key_paths(tmp_path):
    files = FileTool(tmp_path)
    protected = [
        ".npmrc",
        ".pypirc",
        ".aws/credentials",
        ".ssh/id_ed25519",
        "service-private_key.pem",
    ]

    for relative_path in protected:
        with pytest.raises(ValueError, match="Protected"):
            files.read_text(relative_path)


def test_workspace_tools_include_files_commands_and_codex(tmp_path):
    tools = build_workspace_tools(
        Settings(
            _env_file=None,
            agent_workspace=tmp_path,
            enable_codex_tool=True,
        )
    )

    names = [tool.name for tool in tools]
    assert names[:5] == [
        "list_workspace_files",
        "read_workspace_file",
        "write_workspace_file",
        "delete_workspace_path",
        "run_project_command",
    ]
    assert "delegate_to_codex" in names
    assert "delegate_to_factory_droid" in names
    assert "delegate_to_kimi_code" in names


def test_file_tool_blocks_secrets_and_path_escape(tmp_path):
    files = FileTool(tmp_path)
    (tmp_path / ".env").write_text("SECRET=value", encoding="utf-8")

    for path in [".env", "../outside.txt"]:
        try:
            files.read_text(path)
        except (ValueError, PermissionError):
            pass
        else:
            raise AssertionError(f"{path} should be blocked")


def test_file_tool_blocks_runtime_state_by_resolved_casefolded_path(tmp_path):
    files = FileTool(tmp_path)
    checkpoint = tmp_path / "CHECKPOINTS.SQLITE"
    checkpoint.write_text("runtime", encoding="utf-8")
    qdrant = tmp_path / "QDRANT"
    qdrant.mkdir()
    (qdrant / "index.json").write_text("runtime", encoding="utf-8")

    for path in (checkpoint, qdrant / "index.json"):
        try:
            files.read_text(str(path))
        except ValueError as exc:
            assert "runtime state" in str(exc)
        else:
            raise AssertionError(f"{path} should be protected")

    listed = files.list_files()
    assert str(checkpoint) not in listed
    assert str(qdrant / "index.json") not in listed


def test_file_tool_enforces_deny_and_read_only_rules(tmp_path):
    private = tmp_path / "private"
    private.mkdir()
    (private / "hidden.txt").write_text("hidden", encoding="utf-8")
    docs = tmp_path / "docs"
    docs.mkdir()
    guide = docs / "guide.md"
    guide.write_text("guide", encoding="utf-8")
    rules = PermissionRules(
        [tmp_path],
        denied_paths=["private/**"],
        read_only_paths=["docs/**"],
    )
    files = FileTool(tmp_path, permission_rules=rules)

    assert files.read_text("docs/guide.md") == "guide"
    assert str(private / "hidden.txt") not in files.list_files()
    with pytest.raises(PermissionRuleDenied, match="Read-only"):
        files.write_text("docs/guide.md", "changed")
    with pytest.raises(PermissionRuleDenied, match="denied"):
        files.read_text("private/hidden.txt")


def test_file_tool_cannot_bypass_denied_path_through_symlink(tmp_path):
    public = tmp_path / "public"
    public.mkdir()
    target = public / "visible.txt"
    target.write_text("visible", encoding="utf-8")
    private = tmp_path / "private"
    private.mkdir()
    alias = private / "alias.txt"
    try:
        alias.symlink_to(target)
    except OSError:
        pytest.skip("Symlink creation is unavailable on this platform")
    files = FileTool(
        tmp_path,
        permission_rules=PermissionRules([tmp_path], denied_paths=["private/**"]),
    )

    with pytest.raises(PermissionRuleDenied, match="denied"):
        files.read_text("private/alias.txt")


def test_project_command_tool_enforces_explicit_command_rules(tmp_path):
    rules = PermissionRules(
        [tmp_path],
        allowed_commands=[["python", "-m", "compileall"]],
        denied_commands=[["python", "-m", "compileall", "private"]],
    )
    commands = ProjectCommandTool(tmp_path, permission_rules=rules)

    result = commands.run("python", ["-m", "compileall", "-q", "."])
    assert result["success"] is True
    with pytest.raises(PermissionRuleDenied, match="denied"):
        commands.run("python", ["-m", "compileall", "private"])


def test_path_rules_remove_unbounded_command_and_coding_delegate_tools(tmp_path):
    manager = CapabilityManager(
        tmp_path / "config.json",
        skill_roots=[],
        runtime_workspace=tmp_path,
    )
    manager.update_permissions(
        {
            "roots": [str(tmp_path)],
            "command_mode": "controlled",
            "manager_access": True,
            "denied_paths": ["private/**"],
        }
    )

    worktrees = WorktreeManager(
        tmp_path / "managed",
        tmp_path / "worktrees.sqlite",
        allowed_project_roots=[tmp_path],
    )
    try:
        tools = build_workspace_tools(
            Settings(
                _env_file=None,
                agent_workspace=tmp_path,
                enable_codex_tool=True,
                cursor_api_key="test-key",
            ),
            capability_manager=manager,
            worktree_manager=worktrees,
        )
        names = {tool.name for tool in tools}
    finally:
        worktrees.close()

    assert "run_project_command" not in names
    assert "delegate_to_codex" not in names
    assert "delegate_to_factory_droid" not in names
    assert "delegate_to_kimi_code" not in names
    assert "delegate_to_cursor_cloud" not in names
    assert not any("managed_worktree" in name for name in names)


def test_managed_worktree_tools_include_pr_review_update_merge_and_collaboration(tmp_path):
    worktrees = WorktreeManager(
        tmp_path / "managed",
        tmp_path / "worktrees.sqlite",
        allowed_project_roots=[tmp_path],
    )
    try:
        tools = build_workspace_tools(
            Settings(_env_file=None, agent_workspace=tmp_path),
            worktree_manager=worktrees,
        )
    finally:
        worktrees.close()

    by_name = {tool.name: tool for tool in tools}
    assert "get_managed_pull_request" in by_name
    assert "update_managed_pull_request" in by_name
    assert "merge_managed_pull_request" in by_name
    assert "update_managed_pull_request_collaboration" in by_name
    assert "enqueue_managed_pull_request" in by_name
    assert "dequeue_managed_pull_request" in by_name
    assert "update_managed_pull_request_branch" in by_name
    assert "get_managed_pull_requests" in by_name
    assert "batch_update_managed_pull_request_collaboration" in by_name
    assert "update_managed_pull_request_review_thread" in by_name
    assert "update_managed_pull_request_file_viewed" in by_name
    assert "retry_managed_pull_request_merge_group_failed_jobs" in by_name
    assert "plan_managed_pull_request_stack" in by_name
    assert "refresh_managed_pull_request_stack" in by_name
    assert resolve_tool_risk(by_name["get_managed_pull_requests"]).level == "read"
    assert resolve_tool_risk(by_name["get_managed_pull_request"]).level == "read"
    assert resolve_tool_risk(by_name["plan_managed_pull_request_stack"]).level == "read"
    for name in (
        "update_managed_pull_request",
        "merge_managed_pull_request",
        "update_managed_pull_request_collaboration",
        "enqueue_managed_pull_request",
        "dequeue_managed_pull_request",
        "update_managed_pull_request_branch",
        "batch_update_managed_pull_request_collaboration",
        "update_managed_pull_request_review_thread",
        "update_managed_pull_request_file_viewed",
        "retry_managed_pull_request_merge_group_failed_jobs",
        "refresh_managed_pull_request_stack",
    ):
        risk = resolve_tool_risk(by_name[name])
        assert risk.approval == "always"
        assert risk.external_side_effect is True


def test_file_tool_resolves_symlinks_before_authorization(tmp_path):
    workspace = tmp_path / "workspace"
    outside = tmp_path / "outside"
    workspace.mkdir()
    outside.mkdir()
    secret = outside / "note.txt"
    secret.write_text("outside", encoding="utf-8")
    alias = workspace / "alias.txt"
    try:
        alias.symlink_to(secret)
    except OSError as exc:
        pytest.skip(f"symlink creation unavailable: {exc}")

    files = FileTool(workspace)

    try:
        files.read_text("alias.txt")
    except PermissionError:
        pass
    else:
        raise AssertionError("symlink escape should require directory permission")


def test_project_command_allows_tests_but_blocks_arbitrary_python(tmp_path):
    command = ProjectCommandTool(tmp_path)

    result = command.run("python", ["-m", "compileall", "-q", "."])
    assert result["success"] is True
    assert result["exit_code"] == 0

    try:
        command.run("python", ["-c", "print('unsafe')"])
    except ValueError as exc:
        assert "blocked" in str(exc)
    else:
        raise AssertionError("python -c should be blocked")


def test_controlled_command_blocks_paths_outside_authorized_roots(tmp_path):
    workspace = tmp_path / "workspace"
    external = tmp_path / "external"
    workspace.mkdir()
    external.mkdir()
    command = ProjectCommandTool(workspace)

    for arguments in (
        ["-m", "pytest", str(external)],
        ["-m", "ruff", "check", f"--config={external / 'ruff.toml'}", "."],
    ):
        try:
            command.run("python", arguments)
        except PermissionError as exc:
            assert "directory permission" in str(exc)
        else:
            raise AssertionError("controlled commands must not access external paths")


def test_file_and_full_command_tools_use_authorized_external_root(tmp_path):
    workspace = tmp_path / "workspace"
    external = tmp_path / "external"
    workspace.mkdir()
    external.mkdir()
    target = external / "note.txt"
    target.write_text("hello", encoding="utf-8")

    files = FileTool(workspace, allowed_roots=[workspace, external])
    commands = ProjectCommandTool(
        workspace,
        allowed_roots=[workspace, external],
        mode="full",
    )

    assert files.read_text(str(target)) == "hello"
    result = commands.run(
        "python",
        ["-c", "print('ok')"],
        working_directory=str(external),
    )
    assert result["success"] is True
    assert result["exit_code"] == 0


def test_file_tool_deletes_exact_target_but_not_authorized_root(tmp_path):
    files = FileTool(tmp_path)
    target = tmp_path / "generated.txt"
    target.write_text("temporary", encoding="utf-8")

    receipt = files.delete_path(str(target))
    assert receipt["success"] is True
    assert str(target) in receipt["changed_paths"]
    assert receipt["metadata"]["before_sha256"]
    assert not target.exists()

    try:
        files.delete_path(str(tmp_path), recursive=True)
    except ValueError as exc:
        assert "cannot be deleted" in str(exc)
    else:
        raise AssertionError("authorized root deletion must be blocked")


def test_file_write_returns_before_and_after_hash_receipt(tmp_path):
    files = FileTool(tmp_path)
    target = tmp_path / "result.txt"
    target.write_text("before", encoding="utf-8")

    receipt = files.write_text("result.txt", "after")

    assert receipt["success"] is True
    assert receipt["changed_paths"] == [str(target)]
    assert receipt["metadata"]["before_sha256"]
    assert receipt["metadata"]["after_sha256"]
    assert receipt["metadata"]["before_sha256"] != receipt["metadata"]["after_sha256"]


def test_project_command_nonzero_exit_is_structured_failure(tmp_path):
    script = tmp_path / "fail.py"
    script.write_text("raise SystemExit(9)", encoding="utf-8")
    command = ProjectCommandTool(tmp_path, mode="full")

    result = command.run("python", [str(script)])

    assert result["success"] is False
    assert result["exit_code"] == 9
    assert result["error"] is not None


def test_full_command_scrubs_credentials(monkeypatch, tmp_path):
    monkeypatch.setenv("BIGBOX_TEST_API_KEY", "must-not-leak")
    (tmp_path / "probe.py").write_text(
        "import os\nprint(os.getenv('BIGBOX_TEST_API_KEY', 'clean'))\n",
        encoding="utf-8",
    )
    command = ProjectCommandTool(tmp_path, mode="full")

    result = command.run("python", ["probe.py"])

    assert "must-not-leak" not in str(result)
    assert "clean" in result["output"]

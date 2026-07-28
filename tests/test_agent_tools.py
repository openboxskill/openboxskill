from types import SimpleNamespace

import pytest
from langchain_core.tools import StructuredTool

from agents.knowledge_agent import KnowledgeAgent
from config.settings import Settings
from tools.defaults import build_agent_tools, build_workspace_tools
from tools.file_tool import FileTool
from tools.risk import ToolRisk, set_tool_risk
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

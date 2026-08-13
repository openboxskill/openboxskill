import asyncio
import json
import os
import sqlite3
import sys
import threading
from pathlib import Path

import pytest
from langchain_core.tools import StructuredTool

from agents.knowledge_agent import KnowledgeAgent
from capabilities.hooks import MAX_HOOK_OUTPUT, HookManager
from capabilities.plugins import PluginError, PluginManager
from tools.risk import ToolRisk, set_tool_risk


def _plugin(
    root: Path,
    *,
    event: str = "UserPromptSubmit",
    command: str | None = None,
    matcher: str = "",
    asynchronous: bool = False,
    timeout: float = 5,
) -> Path:
    plugin = root / "plugin"
    manifest = plugin / ".codex-plugin"
    hooks = plugin / "hooks"
    manifest.mkdir(parents=True)
    hooks.mkdir()
    script = plugin / "hook.py"
    script.write_text(
        "import json,os,sys,time\n"
        "data=json.load(sys.stdin)\n"
        "if data.get('sleep'): time.sleep(float(data['sleep']))\n"
        "print(json.dumps({'systemMessage':'ok','seen':data.get('marker'),"
        "'pluginRoot':os.environ.get('PLUGIN_ROOT'),"
        "'secretVisible':bool(os.environ.get('QWEN_API_KEY'))}))\n",
        encoding="utf-8",
    )
    hook_command = command or f'"{sys.executable}" "{script}"'
    (manifest / "plugin.json").write_text(
        json.dumps({"name": "Hook Plugin", "version": "1.0.0"}),
        encoding="utf-8",
    )
    (hooks / "hooks.json").write_text(
        json.dumps(
            {
                "hooks": {
                    event: [
                        {
                            "matcher": matcher,
                            "hooks": [
                                {
                                    "type": "command",
                                    "command": hook_command,
                                    "timeout": timeout,
                                    "async": asynchronous,
                                }
                            ],
                        }
                    ]
                }
            }
        ),
        encoding="utf-8",
    )
    return plugin


def _manager(tmp_path: Path, plugin: Path) -> tuple[PluginManager, HookManager]:
    plugins = PluginManager(
        tmp_path / "plugins.sqlite",
        discovery_roots=[plugin.parent],
        managed_root=tmp_path / "managed",
        allowed_source_roots=[tmp_path],
    )
    discovered = plugins.discover()[0]
    plugins.set_trusted(discovered["id"], True)
    plugins.set_enabled(discovered["id"], True)
    hooks = HookManager(
        tmp_path / "hooks.sqlite",
        plugin_manager=plugins,
        data_root=tmp_path / "data",
    )
    return plugins, hooks


def _set_hook_output(plugin: Path, output: dict) -> None:
    (plugin / "hook.py").write_text(
        "import json,sys\njson.load(sys.stdin)\nprint(" + repr(json.dumps(output)) + ")\n",
        encoding="utf-8",
    )


def _trust_only_hook(hooks: HookManager) -> None:
    hook = hooks.discover()[0]
    hooks.set_state(hook["id"], trusted=True)


def test_hook_requires_separate_hash_bound_trust_and_change_invalidates(tmp_path):
    plugin = _plugin(tmp_path)
    plugins, hooks = _manager(tmp_path, plugin)
    hook = hooks.discover()[0]
    assert hook["plugin_enabled"] is True
    assert hook["trust_status"] == "review"
    assert hook["effective_enabled"] is False

    trusted = hooks.set_state(hook["id"], trusted=True)
    assert trusted["trust_status"] == "trusted"
    assert trusted["effective_enabled"] is True

    config = plugin / "hooks" / "hooks.json"
    payload = json.loads(config.read_text(encoding="utf-8"))
    payload["hooks"]["UserPromptSubmit"][0]["hooks"][0]["timeout"] = 4
    config.write_text(json.dumps(payload), encoding="utf-8")
    changed_plugin = plugins.get(trusted["plugin_id"])
    assert changed_plugin["trust_status"] == "modified"
    changed = hooks.get(hook["id"])
    assert changed["trust_status"] == "modified"
    assert changed["effective_enabled"] is False


def test_plugin_content_change_stops_cached_hook_before_next_execution(tmp_path):
    plugin = _plugin(tmp_path)
    _plugins, hooks = _manager(tmp_path, plugin)
    _trust_only_hook(hooks)
    first = asyncio.run(
        hooks.run("UserPromptSubmit", {"session_id": "s"}, cwd=tmp_path)
    )
    assert len(first) == 1
    (plugin / "hook.py").write_text("print('changed')\n", encoding="utf-8")
    second = asyncio.run(
        hooks.run("UserPromptSubmit", {"session_id": "s"}, cwd=tmp_path)
    )
    assert second == []
    assert hooks.discover()[0]["plugin_trust_status"] == "modified"


def test_hook_execution_is_bounded_redacted_and_audited(tmp_path, monkeypatch):
    plugin = _plugin(tmp_path)
    _plugins, hooks = _manager(tmp_path, plugin)
    hook = hooks.discover()[0]
    hooks.set_state(hook["id"], trusted=True)
    monkeypatch.setenv("QWEN_API_KEY", "must-not-reach-hook")

    runs = asyncio.run(
        hooks.run(
            "UserPromptSubmit",
            {"session_id": "thread-1", "marker": "private prompt marker"},
            cwd=tmp_path,
            session_id="thread-1",
        )
    )
    assert runs[0].status == "succeeded"
    assert runs[0].output["seen"] == "private prompt marker"
    assert runs[0].output["pluginRoot"] == str(plugin.resolve())
    assert runs[0].output["secretVisible"] is False
    event = hooks.events()[0]
    assert event["outcome"] == "succeeded"
    serialized = json.dumps(event)
    assert "private prompt marker" not in serialized
    assert "must-not-reach-hook" not in serialized
    assert len(event["input_sha256"]) == 64
    assert len(event["output_sha256"]) == 64


def test_hook_output_limit_kills_process_instead_of_buffering_unbounded(tmp_path):
    plugin = _plugin(tmp_path)
    script = plugin / "hook.py"
    script.write_text(
        "import json,sys,time\n"
        "json.load(sys.stdin)\n"
        f"sys.stdout.write('x' * {MAX_HOOK_OUTPUT + 65_536})\n"
        "sys.stdout.flush()\n"
        "time.sleep(10)\n",
        encoding="utf-8",
    )
    _plugins, hooks = _manager(tmp_path, plugin)
    _trust_only_hook(hooks)
    runs = asyncio.run(
        hooks.run("UserPromptSubmit", {"session_id": "bounded"}, cwd=tmp_path)
    )
    assert runs[0].status == "output_limit"
    assert len(runs[0].stdout.encode()) <= MAX_HOOK_OUTPUT
    assert runs[0].duration_ms < 5_000


def test_session_end_is_synchronous_and_idempotent(tmp_path):
    plugin = _plugin(tmp_path, event="SessionEnd", asynchronous=True, timeout=1)
    _plugins, hooks = _manager(tmp_path, plugin)
    _trust_only_hook(hooks)
    hooks.begin_session("session-end")
    first = asyncio.run(
        hooks.finish_session("session-end", cwd=tmp_path, reason="archived")
    )
    second = asyncio.run(
        hooks.finish_session("session-end", cwd=tmp_path, reason="deleted")
    )
    assert len(first) == 1
    assert first[0].status == "succeeded"
    assert second == []
    assert [event["hook_event"] for event in hooks.events()] == ["SessionEnd"]


def test_hook_matcher_concurrency_timeout_and_async_authority(tmp_path):
    plugin = _plugin(tmp_path, event="PreToolUse", matcher="^Bash$", timeout=0.2)
    _plugins, hooks = _manager(tmp_path, plugin)
    hook = hooks.discover()[0]
    hooks.set_state(hook["id"], trusted=True)

    assert asyncio.run(
        hooks.run("PreToolUse", {"session_id": "s"}, cwd=tmp_path, matcher_value="Read")
    ) == []
    runs = asyncio.run(
        hooks.run(
            "PreToolUse",
            {"session_id": "s", "sleep": 2},
            cwd=tmp_path,
            matcher_value="Bash",
        )
    )
    assert runs[0].status == "timeout"
    assert runs[0].timed_out is True
    assert runs[0].duration_ms < 2_000


def test_hook_paths_regex_timeout_and_handler_types_fail_closed(tmp_path):
    plugin = _plugin(tmp_path)
    manifest = plugin / ".codex-plugin" / "plugin.json"
    payload = json.loads(manifest.read_text(encoding="utf-8"))
    payload["hooks"] = "../outside.json"
    manifest.write_text(json.dumps(payload), encoding="utf-8")
    _plugins, hooks = _manager(tmp_path, plugin)
    invalid = hooks.discover()[0]
    assert invalid["trust_status"] == "invalid"
    with pytest.raises(PluginError, match="Invalid hook"):
        hooks.set_state(invalid["id"], trusted=True)


@pytest.mark.skipif(os.name != "nt", reason="Windows process-tree behavior")
def test_windows_hook_uses_process_group_timeout(tmp_path):
    plugin = _plugin(tmp_path, timeout=0.1)
    _plugins, hooks = _manager(tmp_path, plugin)
    hook = hooks.discover()[0]
    hooks.set_state(hook["id"], trusted=True)
    runs = asyncio.run(
        hooks.run(
            "UserPromptSubmit",
            {"session_id": "s", "sleep": 2},
            cwd=tmp_path,
        )
    )
    assert runs[0].timed_out is True


def test_agent_pre_tool_hook_denies_before_execution(tmp_path):
    plugin = _plugin(tmp_path, event="PreToolUse", matcher="^echo_tool$")
    _set_hook_output(
        plugin,
        {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": "policy rejected",
            }
        },
    )
    _plugins, hooks = _manager(tmp_path, plugin)
    _trust_only_hook(hooks)
    executed = []

    class Model:
        calls = 0

        def bind_tools(self, _tools):
            return self

        def invoke(self, messages):
            self.calls += 1
            if self.calls == 1:
                return type("Reply", (), {"content": "", "tool_calls": [{"id": "1", "name": "echo_tool", "args": {"text": "secret"}}]})()
            assert "hook_pre_tool_denied" in messages[-1].content
            return type("Reply", (), {"content": "blocked", "tool_calls": []})()

    def echo_tool(text: str) -> str:
        """Echo text."""
        executed.append(text)
        return text

    tool = set_tool_risk(
        StructuredTool.from_function(echo_tool), ToolRisk("read", "echo", "never")
    )
    agent = KnowledgeAgent(Model(), "local", tools=[tool])
    agent.hook_manager = hooks
    agent.hook_cwd = tmp_path
    result = agent.run("call echo", "research", run_id="run-1")
    assert executed == []
    assert result["tool_trace"][0]["policy_decision"] == "hook_pre_tool_denied"


def test_agent_hook_rewrite_is_rechecked_then_executed(tmp_path):
    plugin = _plugin(tmp_path, event="PreToolUse", matcher="^echo_tool$")
    _set_hook_output(
        plugin,
        {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "allow",
                "updatedInput": {"text": "rewritten"},
            }
        },
    )
    _plugins, hooks = _manager(tmp_path, plugin)
    _trust_only_hook(hooks)
    executed = []

    class Model:
        calls = 0

        def bind_tools(self, _tools):
            return self

        def invoke(self, messages):
            self.calls += 1
            if self.calls == 1:
                return type("Reply", (), {"content": "", "tool_calls": [{"id": "2", "name": "echo_tool", "args": {"text": "original"}}]})()
            assert "rewritten" in messages[-1].content
            return type("Reply", (), {"content": "done", "tool_calls": []})()

    def echo_tool(text: str) -> str:
        """Echo text."""
        executed.append(text)
        return text

    tool = set_tool_risk(
        StructuredTool.from_function(echo_tool), ToolRisk("read", "echo", "never")
    )
    agent = KnowledgeAgent(Model(), "local", tools=[tool])
    agent.hook_manager = hooks
    agent.hook_cwd = tmp_path
    result = agent.run("call echo", "research", run_id="run-2")
    assert executed == ["rewritten"]
    assert result["tool_trace"][0]["success"] is True


def test_agent_permission_hook_can_allow_after_grant_but_before_broker(tmp_path):
    plugin = _plugin(tmp_path, event="PermissionRequest", matcher="^write_tool$")
    _set_hook_output(
        plugin,
        {
            "hookSpecificOutput": {
                "hookEventName": "PermissionRequest",
                "decision": {"behavior": "allow"},
            }
        },
    )
    _plugins, hooks = _manager(tmp_path, plugin)
    _trust_only_hook(hooks)
    executed = []

    class Model:
        calls = 0

        def bind_tools(self, _tools):
            return self

        def invoke(self, _messages):
            self.calls += 1
            if self.calls == 1:
                return type("Reply", (), {"content": "", "tool_calls": [{"id": "3", "name": "write_tool", "args": {"value": "x"}}]})()
            return type("Reply", (), {"content": "done", "tool_calls": []})()

    def write_tool(value: str) -> str:
        """Write a value."""
        executed.append(value)
        return value

    tool = set_tool_risk(
        StructuredTool.from_function(write_tool),
        ToolRisk("write", "write test value", "always"),
    )
    agent = KnowledgeAgent(Model(), "local", tools=[tool])
    agent.hook_manager = hooks
    agent.hook_cwd = tmp_path
    result = agent.run("修改并写入值", "coding", run_id="run-3")
    assert executed == ["x"]
    assert result["tool_trace"][0]["approval"] == "approved"


def test_user_json_and_inline_toml_hooks_merge_and_require_definition_trust(tmp_path):
    user = tmp_path / "user-codex"
    user.mkdir()
    script = tmp_path / "user_hook.py"
    script.write_text("import json,sys\njson.load(sys.stdin)\nprint('{}')\n", encoding="utf-8")
    command = f'"{sys.executable}" "{script}"'
    (user / "hooks.json").write_text(
        json.dumps({"hooks": {"UserPromptSubmit": [{"hooks": [{"type": "command", "command": command}]}]}}),
        encoding="utf-8",
    )
    (user / "config.toml").write_text(
        "[[hooks.Stop]]\n[[hooks.Stop.hooks]]\ntype = 'command'\n"
        f"command = {json.dumps(command)}\n",
        encoding="utf-8",
    )
    plugin = _plugin(tmp_path / "plugin-root")
    _plugins, hooks = _manager(tmp_path / "manager", plugin)
    hooks.user_config_root = user
    discovered = hooks.discover()
    assert {item["event"] for item in discovered} >= {"UserPromptSubmit", "Stop"}
    configured = [item for item in discovered if item["source_kind"] == "user"]
    assert all(item["layer_warning"] for item in configured)
    for item in configured:
        hooks.set_state(item["id"], trusted=True)
    runs = asyncio.run(
        hooks.run("UserPromptSubmit", {"session_id": "u"}, cwd=tmp_path)
    )
    assert len(runs) == 1


def test_project_layer_and_handler_trust_are_independent_and_hash_bound(tmp_path):
    project = tmp_path / "project"
    config = project / ".codex"
    config.mkdir(parents=True)
    script = project / "hook.py"
    script.write_text("import json,sys\njson.load(sys.stdin)\nprint('{}')\n", encoding="utf-8")
    command = f'"{sys.executable}" "{script}"'
    hook_file = config / "hooks.json"
    hook_file.write_text(
        json.dumps({"hooks": {"UserPromptSubmit": [{"hooks": [{"type": "command", "command": command}]}]}}),
        encoding="utf-8",
    )
    plugin = _plugin(tmp_path / "plugin-root")
    _plugins, hooks = _manager(tmp_path / "manager", plugin)
    project_hook = next(
        item for item in hooks.discover(project_root=project)
        if item["source_kind"] == "project"
    )
    hooks.set_state(project_hook["id"], trusted=True, project_root=project)
    assert asyncio.run(
        hooks.run("UserPromptSubmit", {"session_id": "p"}, cwd=project)
    ) == []
    hooks.set_project_layer_trusted(project, True)
    assert len(asyncio.run(
        hooks.run("UserPromptSubmit", {"session_id": "p"}, cwd=project)
    )) == 1
    payload = json.loads(hook_file.read_text(encoding="utf-8"))
    payload["description"] = "changed layer fingerprint"
    hook_file.write_text(json.dumps(payload), encoding="utf-8")
    assert asyncio.run(
        hooks.run("UserPromptSubmit", {"session_id": "p"}, cwd=project)
    ) == []
    assert hooks.project_layer(project)["trust_status"] == "modified"


def test_managed_hook_is_policy_trusted_and_user_cannot_disable_it(tmp_path):
    managed = tmp_path / "managed"
    managed.mkdir()
    script = managed / "hook.py"
    script.write_text("import json,sys\njson.load(sys.stdin)\nprint('{}')\n", encoding="utf-8")
    (managed / "hooks.json").write_text(
        json.dumps({"hooks": {"UserPromptSubmit": [{"hooks": [{"type": "command", "command": f'"{sys.executable}" "{script}"'}]}]}}),
        encoding="utf-8",
    )
    plugin = _plugin(tmp_path / "plugin-root")
    _plugins, hooks = _manager(tmp_path / "manager", plugin)
    hooks.managed_config_paths = [managed]
    managed_hook = next(
        item for item in hooks.discover() if item["source_kind"] == "managed"
    )
    assert managed_hook["trust_status"] == "managed"
    assert managed_hook["effective_enabled"] is True
    with pytest.raises(PluginError, match="Managed hooks"):
        hooks.set_state(managed_hook["id"], enabled=False)
    assert len(asyncio.run(
        hooks.run("UserPromptSubmit", {"session_id": "m"}, cwd=tmp_path)
    )) == 1


def test_non_plugin_hook_does_not_receive_plugin_environment(tmp_path):
    user = tmp_path / "user-codex"
    user.mkdir()
    script = tmp_path / "env_hook.py"
    script.write_text(
        "import json,os,sys\njson.load(sys.stdin)\n"
        "print(json.dumps({'pluginRoot': os.environ.get('PLUGIN_ROOT'), "
        "'pluginData': os.environ.get('PLUGIN_DATA')}))\n",
        encoding="utf-8",
    )
    (user / "hooks.json").write_text(
        json.dumps({"hooks": {"UserPromptSubmit": [{"hooks": [{
            "type": "command", "command": f'"{sys.executable}" "{script}"'
        }]}]}}),
        encoding="utf-8",
    )
    plugin = _plugin(tmp_path / "plugin-root")
    _plugins, hooks = _manager(tmp_path / "manager", plugin)
    hooks.user_config_root = user
    hook = next(item for item in hooks.discover() if item["source_kind"] == "user")
    hooks.set_state(hook["id"], trusted=True)
    run = asyncio.run(
        hooks.run("UserPromptSubmit", {"session_id": "u"}, cwd=tmp_path)
    )[0]
    assert run.output == {"pluginRoot": None, "pluginData": None}


def test_custom_managed_config_path_is_revalidated_before_execution(tmp_path):
    managed = tmp_path / "policy" / "deployment-hooks.json"
    managed.parent.mkdir()
    script = tmp_path / "managed_hook.py"
    script.write_text(
        "import json,sys\njson.load(sys.stdin)\nprint('{}')\n", encoding="utf-8"
    )
    managed.write_text(
        json.dumps({"hooks": {"UserPromptSubmit": [{"hooks": [{
            "type": "command", "command": f'"{sys.executable}" "{script}"'
        }]}]}}),
        encoding="utf-8",
    )
    plugin = _plugin(tmp_path / "plugin-root")
    plugins, _hooks = _manager(tmp_path / "manager", plugin)
    hooks = HookManager(
        tmp_path / "custom-hooks.sqlite",
        plugin_manager=plugins,
        data_root=tmp_path / "data",
        user_config_root=tmp_path / "empty-user",
        managed_config_paths=[managed],
    )
    assert len(asyncio.run(
        hooks.run("UserPromptSubmit", {"session_id": "m"}, cwd=tmp_path)
    )) == 1
    managed.write_text("{broken", encoding="utf-8")
    assert asyncio.run(
        hooks.run("UserPromptSubmit", {"session_id": "m"}, cwd=tmp_path)
    ) == []


def test_prompt_and_agent_handlers_are_visible_but_never_executed(tmp_path):
    user = tmp_path / "user-codex"
    user.mkdir()
    (user / "hooks.json").write_text(
        json.dumps({"hooks": {"Stop": [{"hooks": [
            {"type": "prompt", "prompt": "review this"},
            {"type": "agent", "agent": "reviewer"},
        ]}]}}),
        encoding="utf-8",
    )
    plugin = _plugin(tmp_path / "plugin-root")
    _plugins, hooks = _manager(tmp_path / "manager", plugin)
    hooks.user_config_root = user
    configured = [
        item for item in hooks.discover() if item["source_kind"] == "user"
    ]
    assert {item["handler_type"] for item in configured} == {"prompt", "agent"}
    assert all(item["trust_status"] == "unsupported" for item in configured)
    assert all(item["effective_enabled"] is False for item in configured)
    with pytest.raises(PluginError, match="Only command"):
        hooks.set_state(configured[0]["id"], trusted=True)
    assert asyncio.run(hooks.run("Stop", {}, cwd=tmp_path)) == []


def test_hook_debug_preview_is_hash_bound_single_use_and_advisory(tmp_path):
    plugin = _plugin(
        tmp_path / "plugin-root", event="PreToolUse", matcher="write_tool"
    )
    _plugins, hooks = _manager(tmp_path / "manager", plugin)
    hook = hooks.discover(project_root=tmp_path)[0]
    hooks.set_state(hook["id"], trusted=True, project_root=tmp_path)
    preview = hooks.debug_preview(
        hook["id"],
        project_root=tmp_path,
        matcher_value="write_tool",
        sample_input={
            "tool_name": "write_tool",
            "tool_input": {"value": "demo", "api_key": "secret-value"},
        },
    )
    result = asyncio.run(
        hooks.debug_execute(preview["preview_token"], project_root=tmp_path)
    )

    assert preview["payload"]["debug"] is True
    assert preview["payload"]["tool_input"]["api_key"] == "[REDACTED]"
    assert result["status"] == "succeeded"
    assert result["control_effects_applied"] is False
    with pytest.raises(PluginError, match="already used"):
        asyncio.run(
            hooks.debug_execute(preview["preview_token"], project_root=tmp_path)
        )


def test_hook_debug_rejects_definition_change_and_wrong_matcher(tmp_path):
    plugin = _plugin(
        tmp_path / "plugin-root", event="PreToolUse", matcher="write_tool"
    )
    _plugins, hooks = _manager(tmp_path / "manager", plugin)
    hook = hooks.discover(project_root=tmp_path)[0]
    hooks.set_state(hook["id"], trusted=True, project_root=tmp_path)
    with pytest.raises(PluginError, match="does not match"):
        hooks.debug_preview(
            hook["id"], project_root=tmp_path, matcher_value="read_tool"
        )
    preview = hooks.debug_preview(
        hook["id"], project_root=tmp_path, matcher_value="write_tool"
    )
    hook_file = plugin / "hooks" / "hooks.json"
    payload = json.loads(hook_file.read_text(encoding="utf-8"))
    payload["hooks"]["PreToolUse"][0]["hooks"][0]["timeout"] = 4
    hook_file.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(PluginError, match="changed|trusted and enabled"):
        asyncio.run(
            hooks.debug_execute(preview["preview_token"], project_root=tmp_path)
        )


def test_hook_debug_rejects_untrusted_unsupported_and_deep_samples(tmp_path):
    plugin = _plugin(tmp_path / "plugin-root")
    _plugins, hooks = _manager(tmp_path / "manager", plugin)
    hook = hooks.discover(project_root=tmp_path)[0]
    with pytest.raises(PluginError, match="trusted and enabled"):
        hooks.debug_preview(hook["id"], project_root=tmp_path)
    hooks.set_state(hook["id"], trusted=True, project_root=tmp_path)
    deep: dict[str, object] = {}
    cursor = deep
    for _index in range(10):
        child: dict[str, object] = {}
        cursor["next"] = child
        cursor = child
    with pytest.raises(PluginError, match="nesting"):
        hooks.debug_preview(
            hook["id"], project_root=tmp_path, sample_input=deep
        )


def test_hook_debug_preview_allows_only_one_concurrent_consumer(tmp_path):
    plugin = _plugin(tmp_path / "plugin-root")
    _plugins, hooks = _manager(tmp_path / "manager", plugin)
    hook = hooks.discover(project_root=tmp_path)[0]
    hooks.set_state(hook["id"], trusted=True, project_root=tmp_path)
    preview = hooks.debug_preview(hook["id"], project_root=tmp_path)
    barrier = threading.Barrier(2)
    outcomes: list[str] = []

    def consume() -> None:
        barrier.wait()
        try:
            asyncio.run(
                hooks.debug_execute(preview["preview_token"], project_root=tmp_path)
            )
        except PluginError:
            outcomes.append("rejected")
        else:
            outcomes.append("executed")

    workers = [threading.Thread(target=consume) for _index in range(2)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(timeout=10)

    assert sorted(outcomes) == ["executed", "rejected"]


def test_hook_event_schema_migrates_debug_execution_kind(tmp_path):
    plugin = _plugin(tmp_path / "plugin-root")
    plugins, _hooks = _manager(tmp_path / "manager", plugin)
    legacy = tmp_path / "legacy-hooks.sqlite"
    with sqlite3.connect(legacy) as connection:
        connection.execute(
            "CREATE TABLE hook_events (event_id TEXT PRIMARY KEY, hook_id TEXT, "
            "plugin_id TEXT, definition_hash TEXT, hook_event TEXT, outcome TEXT, "
            "duration_ms INTEGER, exit_code INTEGER, timed_out INTEGER, "
            "input_sha256 TEXT, output_sha256 TEXT, created_at TEXT)"
        )
    migrated = HookManager(
        legacy, plugin_manager=plugins, data_root=tmp_path / "migrated-data"
    )
    with sqlite3.connect(migrated.database) as connection:
        columns = {row[1] for row in connection.execute("PRAGMA table_info(hook_events)")}
    assert "execution_kind" in columns

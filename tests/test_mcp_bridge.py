"""Security, schema, failure-isolation, and lifecycle tests for MCPBridge."""

from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from capabilities.manager import CapabilityManager
from config.settings import Settings
from tools.mcp_bridge import MCPBridge
from tools.risk import resolve_tool_risk
from web.runtime import RunRegistry, RuntimeContainer


def _pid_exists(pid: int) -> bool:
    if sys.platform == "win32":
        import ctypes

        handle = ctypes.windll.kernel32.OpenProcess(  # type: ignore[attr-defined]
            0x1000,
            False,
            pid,
        )
        if not handle:
            return False
        ctypes.windll.kernel32.CloseHandle(handle)  # type: ignore[attr-defined]
        return True
    try:
        import os

        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _wait_for_exit(pid: int, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not _pid_exists(pid):
            return True
        time.sleep(0.05)
    return not _pid_exists(pid)


def _text(result: dict) -> str:
    return str(result["content"][0]["text"])


def test_real_stdio_discovery_call_error_env_allowlist_and_shutdown(
    tmp_path,
    monkeypatch,
):
    server_path = Path(__file__).parent / "fixtures" / "mcp_stdio_server.py"
    pid_file = tmp_path / "mcp.pid"
    monkeypatch.setenv("BIGBOX_SHOULD_NOT_LEAK", "secret")
    bridge = MCPBridge(
        [
            {
                "id": "local-server",
                "name": "Local Demo",
                "transport": "stdio",
                "command": sys.executable,
                "args": [str(server_path)],
                "environment": {
                    "BIGBOX_MCP_SPIKE_PID_FILE": str(pid_file),
                    "BIGBOX_EXPLICIT_ENV": "allowed",
                },
                "enabled": True,
            }
        ],
        connect_timeout_seconds=5,
        call_timeout_seconds=2,
    )

    tools = bridge.start()
    by_suffix = {
        tool.name.rsplit("__", 1)[-1]: tool
        for tool in tools
    }
    assert {"echo", "add", "environment_present", "fail", "slow"} <= set(
        by_suffix
    )
    assert bridge.diagnostics()["servers"][0]["status"] == "ready"
    assert resolve_tool_risk(by_suffix["echo"]).approval == "always"

    echo = bridge.call_tool(
        by_suffix["echo"].name,
        {"text": "hello"},
    )
    assert echo["ok"] is True
    assert _text(echo) == "hello"

    leaked = bridge.call_tool(
        by_suffix["environment_present"].name,
        {"name": "BIGBOX_SHOULD_NOT_LEAK"},
    )
    explicit = bridge.call_tool(
        by_suffix["environment_present"].name,
        {"name": "BIGBOX_EXPLICIT_ENV"},
    )
    assert _text(leaked) == "false"
    assert _text(explicit) == "true"

    secret = "sk-" + "123456789012345678901234"
    failed = bridge.call_tool(
        by_suffix["fail"].name,
        {"message": secret},
    )
    assert failed["ok"] is False
    assert failed["error_type"] == "MCPToolError"
    assert secret not in str(failed)
    assert "[REDACTED]" in str(failed)
    with pytest.raises(RuntimeError, match="MCPToolError"):
        by_suffix["fail"].invoke({"message": "fail closed"})

    pid = int(pid_file.read_text(encoding="ascii"))
    assert _pid_exists(pid)
    assert bridge.close() is True
    assert bridge.close() is True
    assert _wait_for_exit(pid)


def test_runtime_container_reset_closes_configured_mcp_process(tmp_path):
    server_path = Path(__file__).parent / "fixtures" / "mcp_stdio_server.py"
    pid_file = tmp_path / "runtime-mcp.pid"
    manager = CapabilityManager(tmp_path / "capabilities.json", skill_roots=[])
    manager.add_mcp_server(
        {
            "name": "Runtime Demo",
            "transport": "stdio",
            "command": sys.executable,
            "args": [str(server_path)],
            "environment": {
                "BIGBOX_MCP_SPIKE_PID_FILE": str(pid_file),
            },
        }
    )
    settings = Settings(
        _env_file=None,
        llm_provider="local",
        memory_backend="local",
        bigbox_memory_dir=tmp_path / "data",
        mcp_connect_timeout_seconds=5,
    )
    container = RuntimeContainer(
        settings,
        RunRegistry(),
        capability_manager=manager,
    )

    async def exercise():
        await container.start()
        original_runtime = container.runtime
        names = container.runtime.capabilities["work_agent"]
        assert any(name.startswith("mcp__runtime_demo__") for name in names)
        pid = int(pid_file.read_text(encoding="ascii"))
        assert _pid_exists(pid)
        transition = await container.reset(reason="mcp_test")
        assert transition["status"] == "applied"
        assert transition["generation"] == 2
        assert container.runtime is not original_runtime
        assert _wait_for_exit(pid)
        replacement_pid = int(pid_file.read_text(encoding="ascii"))
        await container.shutdown()
        return pid, replacement_pid

    pid, replacement_pid = asyncio.run(exercise())
    assert _wait_for_exit(pid)
    assert _wait_for_exit(replacement_pid)


class _FakeSession:
    def __init__(self, tools, *, delay: float = 0.0):
        self.tools = tools
        self.delay = delay
        self.closed = False

    async def initialize(self):
        return SimpleNamespace()

    async def list_tools(self, cursor=None):
        return SimpleNamespace(tools=self.tools, nextCursor=None)

    async def call_tool(self, name, arguments):
        if self.delay:
            await asyncio.sleep(self.delay)
        return SimpleNamespace(
            isError=False,
            content=[
                SimpleNamespace(
                    type="text",
                    text=f"{name}:{sorted(arguments)}",
                )
            ],
            structuredContent=None,
        )


def _remote_tool(name: str, schema: dict, description: str = "Remote tool"):
    return SimpleNamespace(
        name=name,
        description=description,
        inputSchema=schema,
    )


def test_failure_isolation_collision_schema_fallback_timeout_and_read_only():
    sessions = {
        "one": _FakeSession(
            [
                _remote_tool(
                    "echo",
                    {
                        "type": "object",
                        "properties": {
                            "text": {"type": "string"},
                            "count": {"type": "integer"},
                        },
                        "required": ["text"],
                    },
                ),
                _remote_tool(
                    "nested",
                    {
                        "type": "object",
                        "properties": {
                            "config": {
                                "type": "object",
                                "properties": {"x": {"type": "string"}},
                            }
                        },
                    },
                ),
            ]
        ),
        "two": _FakeSession(
            [_remote_tool("echo", {"type": "object", "properties": {}})],
            delay=0.2,
        ),
    }
    closed: list[str] = []

    async def factory(server):
        server_id = server["id"]
        if server_id == "broken":
            raise ConnectionError("do not expose this detail")

        async def close():
            sessions[server_id].closed = True
            closed.append(server_id)

        return sessions[server_id], close

    bridge = MCPBridge(
        [
            {
                "id": "one",
                "name": "Same",
                "enabled": True,
                "read_only_tools": ["echo"],
            },
            {
                "id": "two",
                "name": "Same",
                "enabled": True,
            },
            {
                "id": "broken",
                "name": "Broken",
                "enabled": True,
            },
        ],
        connect_timeout_seconds=1,
        call_timeout_seconds=0.05,
        require_approval=False,
        session_factory=factory,
    )

    tools = bridge.start()
    names = [tool.name for tool in tools]
    assert len(names) == 3
    assert len(set(names)) == 3
    assert all(len(name) <= 64 for name in names)
    assert any(name.startswith("mcp__same__echo_") for name in names)
    diagnostics = bridge.diagnostics()
    assert {
        item["id"]: item["status"]
        for item in diagnostics["servers"]
    } == {"one": "ready", "two": "ready", "broken": "unavailable"}

    echo_tools = [tool for tool in tools if "__echo" in tool.name]
    safe_echo = next(
        tool
        for tool in echo_tools
        if resolve_tool_risk(tool).approval == "never"
    )
    assert resolve_tool_risk(safe_echo).level == "read"
    assert safe_echo.args_schema.model_json_schema()["required"] == ["text"]

    nested = next(tool for tool in tools if tool.name.endswith("__nested"))
    assert "payload" in nested.args_schema.model_json_schema()["properties"]

    slow_echo = next(
        tool
        for tool in echo_tools
        if resolve_tool_risk(tool).approval == "always"
    )
    timed_out = bridge.call_tool(slow_echo.name, {})
    assert timed_out["error_type"] == "MCPToolTimeout"

    assert bridge.close() is True
    assert set(closed) <= {"one", "two"}

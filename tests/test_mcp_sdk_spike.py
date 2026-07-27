"""Pin the production MCP v1 API before building the formal bridge."""

from __future__ import annotations

import asyncio
import ctypes
import os
import sys
import time
from importlib.metadata import version
from pathlib import Path

from mcp import ClientSession, StdioServerParameters, types
from mcp.client.stdio import stdio_client


def _pid_exists(pid: int) -> bool:
    if sys.platform == "win32":
        process_query_limited_information = 0x1000
        handle = ctypes.windll.kernel32.OpenProcess(  # type: ignore[attr-defined]
            process_query_limited_information,
            False,
            pid,
        )
        if not handle:
            return False
        ctypes.windll.kernel32.CloseHandle(handle)  # type: ignore[attr-defined]
        return True
    try:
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


async def _exercise_stdio_server(
    server_path: Path,
    pid_file: Path,
) -> tuple[int, str, set[str]]:
    parameters = StdioServerParameters(
        command=sys.executable,
        args=[str(server_path)],
        env={"BIGBOX_MCP_SPIKE_PID_FILE": str(pid_file)},
        cwd=str(server_path.parents[2]),
    )
    async with (
        stdio_client(parameters, errlog=sys.stderr) as (read, write),
        ClientSession(read, write) as session,
    ):
        initialized = await session.initialize()
        listed = await session.list_tools()
        names = {tool.name for tool in listed.tools}
        assert {"echo", "add"} <= names

        echoed = await session.call_tool(
            "echo",
            arguments={"text": "bigbox-spike"},
        )
        assert echoed.isError is False
        assert isinstance(echoed.content[0], types.TextContent)
        assert echoed.content[0].text == "bigbox-spike"

        added = await session.call_tool(
            "add",
            arguments={"a": 2, "b": 3},
        )
        assert added.isError is False
        assert isinstance(added.content[0], types.TextContent)
        assert added.content[0].text == "5"

        pid = int(pid_file.read_text(encoding="ascii"))
        assert _pid_exists(pid)
        return pid, initialized.serverInfo.name, names


def test_mcp_v1_stdio_lifecycle_and_windows_process_recovery(tmp_path):
    sdk_version = tuple(
        int(part)
        for part in version("mcp").split(".")[:2]
    )
    assert (1, 28) <= sdk_version < (2, 0)

    server_path = Path(__file__).parent / "fixtures" / "mcp_stdio_server.py"
    pid, server_name, names = asyncio.run(
        _exercise_stdio_server(server_path, tmp_path / "server.pid")
    )

    assert server_name == "Bigbox MCP SDK spike"
    assert names == {"echo", "add"}
    assert _wait_for_exit(pid), f"MCP stdio child process {pid} was not reaped"

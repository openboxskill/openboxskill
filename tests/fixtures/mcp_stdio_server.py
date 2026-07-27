"""Minimal real stdio server used by the MCP SDK compatibility spike."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

from mcp.server.fastmcp import FastMCP

server = FastMCP("Bigbox MCP SDK spike")


@server.tool()
def echo(text: str) -> str:
    """Return input unchanged."""
    return text


@server.tool()
def add(a: int, b: int) -> int:
    """Add two integers."""
    return a + b


@server.tool()
def environment_present(name: str) -> bool:
    """Report whether one environment key reached the server."""
    return name in os.environ


@server.tool()
def fail(message: str) -> str:
    """Return an MCP protocol tool error."""
    raise ValueError(message)


@server.tool()
async def slow(delay_seconds: float) -> str:
    """Sleep for timeout testing."""
    await asyncio.sleep(delay_seconds)
    return "finished"


if __name__ == "__main__":
    pid_file = os.environ.get("BIGBOX_MCP_SPIKE_PID_FILE")
    if pid_file:
        Path(pid_file).write_text(str(os.getpid()), encoding="ascii")
    server.run(transport="stdio")

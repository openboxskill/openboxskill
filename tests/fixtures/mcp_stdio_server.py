"""Minimal real stdio server used by the MCP SDK compatibility spike."""

from __future__ import annotations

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


if __name__ == "__main__":
    pid_file = os.environ.get("BIGBOX_MCP_SPIKE_PID_FILE")
    if pid_file:
        Path(pid_file).write_text(str(os.getpid()), encoding="ascii")
    server.run(transport="stdio")

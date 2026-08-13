"""Execution contracts and runtime support.

The package root preserves the former ``core.execution`` public API.
"""

from core.execution.contracts import (
    DESTRUCTIVE_TOOLS,
    EXECUTE_TOOLS,
    EXTERNAL_TOOLS,
    READ_TOOLS,
    WRITE_TOOLS,
    CollaborationMode,
    ExecutionContract,
    ExecutionIntent,
    ToolGrant,
    ToolResult,
    build_execution_contract,
    normalize_tool_result,
)

__all__ = [
    "DESTRUCTIVE_TOOLS",
    "EXECUTE_TOOLS",
    "EXTERNAL_TOOLS",
    "READ_TOOLS",
    "WRITE_TOOLS",
    "CollaborationMode",
    "ExecutionContract",
    "ExecutionIntent",
    "ToolGrant",
    "ToolResult",
    "build_execution_contract",
    "normalize_tool_result",
]

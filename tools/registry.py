"""LangChain-compatible tool registry for future platform connectors."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from langchain_core.tools import BaseTool, StructuredTool

from tools.risk import ToolRisk, ToolRiskResolver, set_tool_risk


class ToolRegistry:
    """Register trusted Python functions as LangChain structured tools."""

    def __init__(self) -> None:
        self._tools: dict[str, BaseTool] = {}

    def register(
        self,
        tool: BaseTool,
        *,
        risk: ToolRisk | ToolRiskResolver | None = None,
        replace: bool = False,
    ) -> BaseTool:
        """Register a tool and reject accidental name collisions."""
        if tool.name in self._tools and not replace:
            raise ValueError(f"Tool already registered: {tool.name}")
        if risk is not None:
            set_tool_risk(tool, risk)
        self._tools[tool.name] = tool
        return tool

    def register_function(
        self,
        function: Callable[..., Any],
        *,
        name: str,
        description: str,
        risk: ToolRisk | ToolRiskResolver | None = None,
    ) -> BaseTool:
        """Wrap a typed callable in LangChain's StructuredTool."""
        return self.register(
            StructuredTool.from_function(
                function,
                name=name,
                description=description,
            ),
            risk=risk,
        )

    def all(self) -> list[BaseTool]:
        """Return tools in registration order."""
        return list(self._tools.values())

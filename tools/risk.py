"""Fail-closed risk metadata for tools exposed to Bigbox agents."""

from __future__ import annotations

import weakref
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from typing import Any, Literal, TypeAlias

from langchain_core.tools import BaseTool

RiskLevel = Literal["read", "write", "execute", "destructive"]
ApprovalPolicy = Literal["never", "conditional", "always"]

_RISK_LEVELS = frozenset({"read", "write", "execute", "destructive"})
_APPROVAL_POLICIES = frozenset({"never", "conditional", "always"})
_METADATA_KEY = "bigbox_risk"


@dataclass(frozen=True, slots=True)
class ToolRisk:
    """Machine-readable risk facts used by the approval layer."""

    level: RiskLevel
    summary: str
    approval: ApprovalPolicy
    external_side_effect: bool = False

    def __post_init__(self) -> None:
        if self.level not in _RISK_LEVELS:
            raise ValueError(f"Unsupported tool risk level: {self.level}")
        if self.approval not in _APPROVAL_POLICIES:
            raise ValueError(f"Unsupported approval policy: {self.approval}")
        if not isinstance(self.summary, str) or not self.summary.strip():
            raise ValueError("Tool risk summary must not be empty")
        if type(self.external_side_effect) is not bool:
            raise ValueError("external_side_effect must be a boolean")


ToolRiskResolver: TypeAlias = Callable[[dict[str, Any]], ToolRisk]

UNKNOWN_TOOL_RISK = ToolRisk(
    level="execute",
    summary="未标注或无法解析风险的工具",
    approval="always",
    external_side_effect=True,
)

# LangChain tools are weak-referenceable but intentionally unhashable. Keying by
# object id plus an identity-checked weakref gives dynamic resolvers process-local
# lifetime without putting Python callables into serializable tool metadata.
_DYNAMIC_RESOLVERS: dict[
    int,
    tuple[weakref.ReferenceType[BaseTool], ToolRiskResolver],
] = {}


def set_tool_risk(
    tool: BaseTool,
    risk: ToolRisk | ToolRiskResolver,
) -> BaseTool:
    """Attach serializable risk facts and retain dynamic logic out-of-band."""
    metadata = dict(tool.metadata or {})
    key = id(tool)

    if isinstance(risk, ToolRisk):
        _DYNAMIC_RESOLVERS.pop(key, None)
        metadata[_METADATA_KEY] = asdict(risk)
    elif callable(risk):
        reference = weakref.ref(
            tool,
            lambda _reference, resolver_key=key: _DYNAMIC_RESOLVERS.pop(
                resolver_key,
                None,
            ),
        )
        _DYNAMIC_RESOLVERS[key] = (reference, risk)
        metadata[_METADATA_KEY] = {
            **asdict(UNKNOWN_TOOL_RISK),
            "dynamic": True,
        }
    else:
        raise TypeError("risk must be a ToolRisk or callable resolver")

    tool.metadata = metadata
    return tool


def resolve_tool_risk(
    tool: BaseTool,
    arguments: Mapping[str, Any] | None = None,
) -> ToolRisk:
    """Resolve risk for one call, defaulting to mandatory approval on failure."""
    dynamic = _DYNAMIC_RESOLVERS.get(id(tool))
    if dynamic is not None and dynamic[0]() is tool:
        try:
            resolved = dynamic[1](dict(arguments or {}))
        # A third-party resolver may fail in any way; approval must still close.
        except Exception:  # noqa: BLE001
            return UNKNOWN_TOOL_RISK
        return resolved if isinstance(resolved, ToolRisk) else UNKNOWN_TOOL_RISK

    try:
        metadata = tool.metadata or {}
        raw = metadata.get(_METADATA_KEY)
        if not isinstance(raw, Mapping):
            return UNKNOWN_TOOL_RISK
        return ToolRisk(
            level=raw["level"],
            summary=raw["summary"],
            approval=raw["approval"],
            external_side_effect=raw.get("external_side_effect", False),
        )
    except (KeyError, TypeError, ValueError, AttributeError):
        return UNKNOWN_TOOL_RISK

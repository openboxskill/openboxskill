"""Deterministic trust labels and secret redaction for persistence boundaries."""

from __future__ import annotations

import re
from collections.abc import Mapping
from enum import StrEnum
from typing import Any

REDACTED = "[REDACTED]"


class TrustLevel(StrEnum):
    """Control data is trusted; retrieved and tool-provided content is not."""

    SYSTEM = "system"
    USER_INTENT = "user_intent"
    UNTRUSTED_EXTERNAL = "untrusted_external"
    UNTRUSTED_MEMORY = "untrusted_memory"
    UNTRUSTED_TOOL_OUTPUT = "untrusted_tool_output"


_SECRET_KEY_PARTS = (
    "api_key",
    "apikey",
    "authorization",
    "cookie",
    "credential",
    "password",
    "passwd",
    "private_key",
    "secret",
    "token",
)
_SECRET_PATTERNS = (
    re.compile(r"(?i)\b(?:bearer|basic)\s+[a-z0-9._~+/=-]+"),
    re.compile(
        r"(?i)\b(api[_-]?key|authorization|password|passwd|secret|token)"
        r"(\s*[:=]\s*)([^\s,;}\]]+)"
    ),
    re.compile(
        r"(?<![A-Za-z0-9])"
        r"(?:sk-[A-Za-z0-9_-]{8,}|github_pat_[A-Za-z0-9_]{8,})\b"
    ),
    re.compile(
        r"(?<![A-Za-z0-9])"
        r"(?:gh[pousr]_[A-Za-z0-9]{8,}|xox[baprs]-[A-Za-z0-9-]{8,})\b"
    ),
    re.compile(
        r"-----BEGIN (?:OPENSSH |RSA |EC |DSA )?PRIVATE KEY-----"
        r".*?-----END (?:OPENSSH |RSA |EC |DSA )?PRIVATE KEY-----",
        re.DOTALL,
    ),
)


def is_secret_key(key: str) -> bool:
    normalized = key.casefold().replace("-", "_")
    if normalized.endswith(("_tokens", "_token_count")):
        return False
    return any(part in normalized for part in _SECRET_KEY_PARTS)


def redact_text(value: object) -> str:
    """Remove common credential forms without retaining the original value."""
    text = (
        value.decode("utf-8", errors="replace")
        if isinstance(value, bytes)
        else str(value)
    )
    for pattern in _SECRET_PATTERNS:
        if pattern.groups >= 3:
            text = pattern.sub(
                lambda match: f"{match.group(1)}{match.group(2)}{REDACTED}",
                text,
            )
        else:
            text = pattern.sub(REDACTED, text)
    return text


def redact_data(value: Any) -> Any:
    """Recursively redact mappings and sequences before any persistence."""
    if isinstance(value, Mapping):
        return {
            str(key): REDACTED if is_secret_key(str(key)) else redact_data(item)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple, set, frozenset)):
        return [redact_data(item) for item in value]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return redact_text(value)

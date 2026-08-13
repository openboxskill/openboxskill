"""Deterministic user-owned path and command permission rules."""

from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from core.safety.trust import redact_text


def normalize_path_patterns(values: Any) -> list[str]:
    """Normalize bounded, root-relative glob patterns."""
    if not isinstance(values, list) or len(values) > 100:
        raise ValueError("Path permission rules must be a list of at most 100 patterns")
    normalized = []
    for raw in values:
        pattern = str(raw).strip().replace("\\", "/")
        while pattern.startswith("./"):
            pattern = pattern[2:]
        parts = pattern.split("/")
        if (
            not pattern
            or len(pattern) > 300
            or pattern.startswith(("/", "~"))
            or re.match(r"^[A-Za-z]:", pattern)
            or ".." in parts
            or any(character in pattern for character in ("\0", "\r", "\n"))
        ):
            raise ValueError(f"Invalid relative path permission pattern: {pattern}")
        if pattern not in normalized:
            normalized.append(pattern)
    return normalized


def normalize_command_prefixes(values: Any) -> list[list[str]]:
    """Normalize bounded, secret-free argv prefixes without shell parsing."""
    if not isinstance(values, list) or len(values) > 100:
        raise ValueError("Command rules must be a list of at most 100 prefixes")
    normalized: list[list[str]] = []
    seen: set[tuple[str, ...]] = set()
    for raw in values:
        if not isinstance(raw, list) or not 1 <= len(raw) <= 20:
            raise ValueError("Each command rule must contain 1 to 20 argv tokens")
        prefix = [str(token).strip() for token in raw]
        if any(
            not token
            or len(token) > 500
            or any(character in token for character in ("\0", "\r", "\n"))
            or redact_text(token) != token
            for token in prefix
        ):
            raise ValueError("Command rule contains an invalid or sensitive token")
        identity = tuple(prefix)
        if identity not in seen:
            seen.add(identity)
            normalized.append(prefix)
    return normalized


@dataclass(frozen=True, slots=True)
class PermissionDecision:
    """Value-free explanation safe for events and durable execution traces."""

    code: str
    scope: str
    category: str
    operation: str
    rule_sha256: str | None = None

    def to_dict(self) -> dict[str, str | None]:
        return asdict(self)


def permission_rule_fingerprint(rule: object) -> str:
    canonical = json.dumps(rule, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


class PermissionRuleDenied(PermissionError):
    """A normalized user rule denied one otherwise authorized operation."""

    def __init__(self, message: str, decision: PermissionDecision) -> None:
        super().__init__(message)
        self.decision = decision


class PermissionRules:
    """Apply deny-first rules without expanding the authorized-root boundary."""

    def __init__(
        self,
        roots: list[str | Path],
        *,
        denied_paths: list[str] | None = None,
        read_only_paths: list[str] | None = None,
        allowed_commands: list[list[str]] | None = None,
        denied_commands: list[list[str]] | None = None,
        invalid_policy: bool = False,
        scope: str = "global",
    ) -> None:
        self.roots = sorted(
            {Path(root).expanduser().resolve() for root in roots},
            key=lambda item: len(item.parts),
            reverse=True,
        )
        self.denied_paths = tuple(denied_paths or ())
        self.read_only_paths = tuple(read_only_paths or ())
        self.allowed_commands = tuple(tuple(item) for item in (allowed_commands or ()))
        self.denied_commands = tuple(tuple(item) for item in (denied_commands or ()))
        self.invalid_policy = invalid_policy
        self.scope = scope

    def _deny(
        self,
        message: str,
        *,
        code: str,
        category: str,
        operation: str,
        rule: object | None = None,
    ) -> None:
        raise PermissionRuleDenied(
            message,
            PermissionDecision(
                code=code,
                scope=self.scope,
                category=category,
                operation=operation,
                rule_sha256=(permission_rule_fingerprint(rule) if rule is not None else None),
            ),
        )

    def _is_excepted(
        self,
        exception: PermissionDecision | None,
        *,
        code: str,
        category: str,
        operation: str,
        rule: object | None = None,
    ) -> bool:
        """Match one exact, already-approved decision without weakening others."""
        if exception is None:
            return False
        fingerprint = permission_rule_fingerprint(rule) if rule is not None else None
        return (
            exception.code == code
            and exception.scope == self.scope
            and exception.category == category
            and exception.operation == operation
            and exception.rule_sha256 == fingerprint
        )

    @classmethod
    def from_policy(
        cls,
        policy: dict[str, Any],
        roots: list[str | Path],
    ) -> PermissionRules:
        return cls(
            roots,
            denied_paths=list(policy.get("denied_paths") or []),
            read_only_paths=list(policy.get("read_only_paths") or []),
            allowed_commands=list(policy.get("allowed_commands") or []),
            denied_commands=list(policy.get("denied_commands") or []),
            invalid_policy=policy.get("rules_status") == "invalid_blocked",
        )

    @property
    def path_restricted(self) -> bool:
        return bool(self.invalid_policy or self.denied_paths or self.read_only_paths)

    def check_path(
        self,
        path: str | Path,
        operation: str,
        *,
        exception: PermissionDecision | None = None,
    ) -> None:
        if self.invalid_policy:
            self._deny(
                "Permission rules are invalid; file access is blocked until corrected",
                code="permission_policy_invalid",
                category="configuration",
                operation=operation,
            )
        normalized = Path(os.path.abspath(Path(path).expanduser()))
        relative = self._relative_path(normalized)
        denied = self._matching_pattern(relative, self.denied_paths)
        if denied and not self._is_excepted(
            exception,
            code="path_denied",
            category="path",
            operation=operation,
            rule=denied,
        ):
            self._deny(
                f"Permission rule denied {operation} for {relative}",
                code="path_denied",
                category="path",
                operation=operation,
                rule=denied,
            )
        read_only = self._matching_pattern(relative, self.read_only_paths)
        if (
            read_only
            and operation in {"write", "delete", "execute"}
            and not self._is_excepted(
                exception,
                code="path_read_only",
                category="path",
                operation=operation,
                rule=read_only,
            )
        ):
            self._deny(
                f"Read-only permission rule denied {operation} for {relative}",
                code="path_read_only",
                category="path",
                operation=operation,
                rule=read_only,
            )

    def check_command(
        self,
        program: str,
        arguments: list[str],
        *,
        exception: PermissionDecision | None = None,
    ) -> None:
        if self.invalid_policy:
            self._deny(
                "Permission rules are invalid; commands are blocked until corrected",
                code="permission_policy_invalid",
                category="configuration",
                operation="execute",
            )
        command = (program, *arguments)
        denied = self._matching_command(command, self.denied_commands)
        if denied and not self._is_excepted(
            exception,
            code="command_denied",
            category="command",
            operation="execute",
            rule=denied,
        ):
            self._deny(
                "Command denied by permission rule",
                code="command_denied",
                category="command",
                operation="execute",
                rule=denied,
            )
        if self.allowed_commands:
            allowed = self._matching_command(command, self.allowed_commands)
            if not allowed and not self._is_excepted(
                exception,
                code="command_not_allowed",
                category="command",
                operation="execute",
            ):
                self._deny(
                    "Command is not in the permission allowlist",
                    code="command_not_allowed",
                    category="command",
                    operation="execute",
                )
        elif self.path_restricted and not self._is_excepted(
            exception,
            code="command_allowlist_required",
            category="command",
            operation="execute",
        ):
            self._deny(
                "Commands are disabled while path restrictions are active; "
                "add an explicit command prefix to allow execution",
                code="command_allowlist_required",
                category="command",
                operation="execute",
            )

    def _relative_path(self, path: Path) -> str:
        root = next(
            (candidate for candidate in self.roots if path == candidate or candidate in path.parents),
            None,
        )
        if root is None:
            self._deny(
                f"Path is outside permission-rule roots: {path}",
                code="path_outside_roots",
                category="root",
                operation="access",
            )
        relative = path.relative_to(root).as_posix()
        return relative or "."

    @staticmethod
    def _matching_pattern(relative: str, patterns: tuple[str, ...]) -> str | None:
        folded = relative.casefold() if os.name == "nt" else relative
        for pattern in patterns:
            candidate = pattern.casefold() if os.name == "nt" else pattern
            base = candidate.removesuffix("/**")
            if fnmatch.fnmatchcase(folded, candidate) or (
                candidate.endswith("/**") and (folded == base or folded.startswith(f"{base}/"))
            ):
                return pattern
        return None

    @staticmethod
    def _matching_command(
        command: tuple[str, ...],
        rules: tuple[tuple[str, ...], ...],
    ) -> tuple[str, ...] | None:
        folded_command = tuple(
            token.casefold() if os.name == "nt" else token for token in command
        )
        for rule in rules:
            folded_rule = tuple(
                token.casefold() if os.name == "nt" else token for token in rule
            )
            if len(folded_rule) <= len(command) and folded_command[: len(rule)] == folded_rule:
                return rule
        return None

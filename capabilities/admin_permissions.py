"""Read-only deployment permission boundary and deterministic policy merge."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from capabilities.permission_rules import (
    normalize_command_prefixes,
    normalize_path_patterns,
)

_MODE_ORDER = {"off": 0, "controlled": 1, "full": 2}


def load_admin_permission_policy(path: str | Path | None) -> dict[str, Any]:
    """Load a deployment-owned policy; configured errors fail closed."""
    if path is None:
        return {"status": "inactive", "revision": "", "policy": {}}
    source = Path(path).expanduser().resolve()
    try:
        raw = json.loads(source.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise TypeError("Managed permission policy must be an object")
        roots_restricted = "allowed_roots" in raw
        allowed_roots = _normalize_roots(raw.get("allowed_roots", []))
        max_mode = str(raw.get("max_command_mode", "full"))
        if max_mode not in _MODE_ORDER:
            raise ValueError("Invalid managed command mode")
        forced_owner = raw.get("forced_execution_owner")
        if forced_owner not in {None, "manager", "work"}:
            raise ValueError("Invalid managed execution owner")
        policy = {
            "allowed_roots": allowed_roots,
            "roots_restricted": roots_restricted,
            "denied_paths": normalize_path_patterns(raw.get("denied_paths", [])),
            "read_only_paths": normalize_path_patterns(raw.get("read_only_paths", [])),
            "allowed_commands": normalize_command_prefixes(
                raw.get("allowed_commands", [])
            ),
            "denied_commands": normalize_command_prefixes(
                raw.get("denied_commands", [])
            ),
            "max_command_mode": max_mode,
            "manager_access_allowed": bool(raw.get("manager_access_allowed", True)),
            "forced_execution_owner": forced_owner,
        }
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return {
            "status": "invalid_blocked",
            "revision": _fingerprint({"status": "invalid_blocked"}),
            "policy": {},
        }
    return {
        "status": "active",
        "revision": _fingerprint(policy),
        "policy": policy,
    }


def merge_admin_permission_policy(
    user_policy: dict[str, Any],
    managed: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Apply the managed policy as an outer maximum that cannot add authority."""
    return merge_outer_permission_policy(
        user_policy,
        managed,
        summary_key="admin_policy",
        fail_closed_source="managed_fail_closed",
        intersect_source="managed_intersection",
    )


def merge_outer_permission_policy(
    user_policy: dict[str, Any],
    outer: dict[str, Any],
    *,
    summary_key: str | None,
    fail_closed_source: str,
    intersect_source: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Apply one outer policy layer as a maximum that cannot add authority."""
    status = outer["status"]
    summary = admin_policy_summary(outer)
    if status == "inactive":
        return _embed_summary(user_policy, summary_key, summary), summary
    if status == "invalid_blocked":
        blocked = {
            **user_policy,
            "roots": [],
            "command_mode": "off",
            "manager_access": False,
            "execution_owner": "work",
            "denied_paths": [],
            "read_only_paths": [],
            "allowed_commands": [],
            "denied_commands": [],
            "rules_status": "invalid_blocked",
            "roots_source": fail_closed_source,
        }
        return _embed_summary(blocked, summary_key, summary), summary

    policy = outer["policy"]
    roots = (
        _intersect_roots(user_policy["roots"], policy["allowed_roots"])
        if policy["roots_restricted"]
        else list(user_policy["roots"])
    )
    allowed_commands = _intersect_commands(
        user_policy["allowed_commands"],
        policy["allowed_commands"],
    )
    manager_access = bool(user_policy["manager_access"])
    manager_access = manager_access and policy["manager_access_allowed"]
    owner = policy["forced_execution_owner"] or user_policy["execution_owner"]
    if owner == "manager" and not manager_access:
        owner = "work"
    effective = {
        **user_policy,
        "roots": roots,
        "command_mode": min(
            user_policy["command_mode"],
            policy["max_command_mode"],
            key=_MODE_ORDER.__getitem__,
        ),
        "manager_access": manager_access,
        "execution_owner": owner,
        "denied_paths": _unique(
            [*user_policy["denied_paths"], *policy["denied_paths"]]
        ),
        "read_only_paths": _unique(
            [*user_policy["read_only_paths"], *policy["read_only_paths"]]
        ),
        "allowed_commands": allowed_commands,
        "denied_commands": _unique(
            [*user_policy["denied_commands"], *policy["denied_commands"]]
        ),
        "roots_source": intersect_source,
    }
    return _embed_summary(effective, summary_key, summary), summary


def _embed_summary(
    policy: dict[str, Any],
    summary_key: str | None,
    summary: dict[str, Any],
) -> dict[str, Any]:
    if summary_key is None:
        return policy
    return {**policy, summary_key: summary}


def admin_policy_summary(managed: dict[str, Any]) -> dict[str, Any]:
    policy = managed.get("policy") or {}
    return {
        "status": managed["status"],
        "revision": managed.get("revision", ""),
        "counts": {
            key: len(policy.get(key) or [])
            for key in (
                "allowed_roots", "denied_paths", "read_only_paths",
                "allowed_commands", "denied_commands",
            )
        },
        "max_command_mode": policy.get("max_command_mode"),
        "manager_access_allowed": policy.get("manager_access_allowed"),
        "forced_execution_owner": policy.get("forced_execution_owner"),
        "roots_restricted": bool(policy.get("roots_restricted")),
    }


def _normalize_roots(values: Any) -> list[str]:
    if not isinstance(values, list) or len(values) > 100:
        raise ValueError("Managed allowed roots must be a bounded list")
    return _unique([str(Path(str(item)).expanduser().resolve()) for item in values])


def _intersect_roots(inner: list[str], outer: list[str]) -> list[str]:
    result: list[str] = []
    for inner_value in inner:
        inner_path = Path(inner_value).resolve()
        for outer_value in outer:
            outer_path = Path(outer_value).resolve()
            if inner_path == outer_path or outer_path in inner_path.parents:
                result.append(str(inner_path))
            elif inner_path in outer_path.parents:
                result.append(str(outer_path))
    return _unique(result)


def _intersect_commands(
    inner: list[list[str]],
    outer: list[list[str]],
) -> list[list[str]]:
    if not inner:
        return [list(item) for item in outer]
    if not outer:
        return [list(item) for item in inner]
    result: list[list[str]] = []
    for left in inner:
        for right in outer:
            shorter, longer = (left, right) if len(left) <= len(right) else (right, left)
            if longer[: len(shorter)] == shorter and longer not in result:
                result.append(list(longer))
    return result


def _unique(values: list[Any]) -> list[Any]:
    result: list[Any] = []
    for value in values:
        if value not in result:
            result.append(value)
    return result


def _fingerprint(value: dict[str, Any]) -> str:
    canonical = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()

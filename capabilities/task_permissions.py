"""Per-task permission overlays that can only narrow user-level authority."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

from capabilities.org_policy import ORG_FAIL_CLOSED_STATUSES
from capabilities.permission_rules import (
    PermissionDecision,
    PermissionRuleDenied,
    PermissionRules,
    normalize_command_prefixes,
    normalize_path_patterns,
)

_FILE_OPERATIONS = {
    "list_workspace_files": ("relative_path", "read"),
    "read_workspace_file": ("relative_path", "read"),
    "write_workspace_file": ("relative_path", "write"),
    "delete_workspace_path": ("path", "delete"),
}
SIMULATABLE_PERMISSION_TOOLS = frozenset({*_FILE_OPERATIONS, "run_project_command"})
EXCEPTION_ELIGIBLE_CODES = frozenset(
    {
        "path_denied",
        "path_read_only",
        "command_denied",
        "command_not_allowed",
        "command_allowlist_required",
    }
)
GIT_DELIVERY_TOOLS = frozenset(
    {
        "get_managed_worktree_status",
        "get_managed_worktree_diff",
        "stage_managed_worktree_paths",
        "unstage_managed_worktree_paths",
        "commit_managed_worktree",
        "push_managed_worktree",
        "create_managed_pull_request",
    }
)
_CODING_DELEGATES = frozenset(
    {
        "delegate_to_codex",
        "delegate_to_factory_droid",
        "delegate_to_kimi_code",
        "delegate_to_cursor_cloud",
    }
)
_LOCAL_PERMISSION_TOOLS = frozenset(
    {
        *_FILE_OPERATIONS,
        "run_project_command",
        *_CODING_DELEGATES,
        *GIT_DELIVERY_TOOLS,
    }
)


def _revision(policy: dict[str, Any]) -> str:
    canonical = json.dumps(
        policy,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode()).hexdigest()


def empty_task_permission_policy() -> dict[str, Any]:
    """Return the stable legacy-compatible empty overlay."""
    content = {
        "roots": [],
        "denied_paths": [],
        "read_only_paths": [],
        "allowed_commands": [],
        "denied_commands": [],
        "rules_status": "current",
    }
    return {**content, "revision": _revision(content)}


def normalize_task_permission_policy(
    payload: Any,
    global_roots: list[str | Path],
    *,
    require_existing_roots: bool = True,
) -> dict[str, Any]:
    """Validate a task overlay and prove selected roots do not expand authority."""
    if payload is None or payload == "":
        return empty_task_permission_policy()
    if not isinstance(payload, dict):
        raise TypeError("Task permission policy must be an object")
    roots_value = payload.get("roots", [])
    if not isinstance(roots_value, list) or len(roots_value) > 30:
        raise ValueError("Task roots must be a list of at most 30 directories")
    authorized = [Path(item).expanduser().resolve() for item in global_roots]
    selected: list[str] = []
    for raw in roots_value:
        root = Path(str(raw)).expanduser().resolve()
        if require_existing_roots and not root.is_dir():
            raise ValueError(f"Task directory does not exist: {root}")
        if not any(root == outer or outer in root.parents for outer in authorized):
            raise ValueError(f"Task directory is outside global authorization: {root}")
        if str(root) not in selected:
            selected.append(str(root))
    content = {
        "roots": selected,
        "denied_paths": normalize_path_patterns(payload.get("denied_paths", [])),
        "read_only_paths": normalize_path_patterns(payload.get("read_only_paths", [])),
        "allowed_commands": normalize_command_prefixes(
            payload.get("allowed_commands", [])
        ),
        "denied_commands": normalize_command_prefixes(
            payload.get("denied_commands", [])
        ),
        "rules_status": "current",
    }
    return {**content, "revision": _revision(content)}


def load_task_permission_policy(
    payload: Any,
    global_roots: list[str | Path],
) -> dict[str, Any]:
    """Load persisted data fail-closed when it was externally corrupted."""
    if isinstance(payload, dict) and payload.get("rules_status") == "invalid_blocked":
        blocked = empty_task_permission_policy()
        blocked.pop("revision", None)
        blocked["rules_status"] = "invalid_blocked"
        return {**blocked, "revision": _revision(blocked)}
    try:
        return normalize_task_permission_policy(
            payload,
            global_roots,
            require_existing_roots=False,
        )
    except (TypeError, ValueError):
        blocked = empty_task_permission_policy()
        blocked.pop("revision", None)
        blocked["rules_status"] = "invalid_blocked"
        return {**blocked, "revision": _revision(blocked)}


class TaskPermissionGuard:
    """Enforce one normalized task overlay before global tool execution."""

    def __init__(
        self,
        workspace: str | Path,
        global_roots: list[str | Path],
        policy: Any,
        *,
        root_aliases: list[tuple[str | Path, str | Path]] | None = None,
    ) -> None:
        self.workspace = Path(workspace).expanduser().resolve()
        self.global_roots = [Path(item).expanduser().resolve() for item in global_roots]
        self.policy = load_task_permission_policy(policy, self.global_roots)
        selected = self.policy["roots"]
        selected_roots = [Path(item).resolve() for item in selected]
        aliased_roots: list[Path] = []
        if selected_roots:
            for source_value, destination_value in root_aliases or []:
                source = Path(source_value).expanduser().resolve()
                destination = Path(destination_value).expanduser().resolve()
                if not any(
                    destination == outer or outer in destination.parents
                    for outer in self.global_roots
                ):
                    continue
                for selected_root in selected_roots:
                    if selected_root == source or selected_root in source.parents:
                        aliased_roots.append(destination)
                    elif source in selected_root.parents:
                        aliased_roots.append(
                            destination / selected_root.relative_to(source)
                        )
        self.roots = [*selected_roots, *aliased_roots] or self.global_roots
        self.root_restricted = bool(selected)
        self.rules = PermissionRules(
            self.roots,
            denied_paths=self.policy["denied_paths"],
            read_only_paths=self.policy["read_only_paths"],
            allowed_commands=self.policy["allowed_commands"],
            denied_commands=self.policy["denied_commands"],
            invalid_policy=self.policy["rules_status"] == "invalid_blocked",
            scope="task",
        )

    @property
    def active(self) -> bool:
        return bool(
            self.root_restricted
            or self.rules.path_restricted
            or self.rules.allowed_commands
            or self.rules.denied_commands
        )

    @property
    def path_restricted(self) -> bool:
        return self.root_restricted or self.rules.path_restricted

    def restrict_tool_names(self, tool_names: tuple[str, ...]) -> tuple[str, ...]:
        """Remove tools whose effects cannot satisfy the task overlay."""
        if not self.active:
            return tool_names
        allowed = set(tool_names)
        if self.policy["rules_status"] == "invalid_blocked":
            allowed.difference_update(_LOCAL_PERMISSION_TOOLS)
            allowed = {name for name in allowed if not name.startswith("mcp__")}
        elif self.path_restricted:
            allowed.difference_update(_CODING_DELEGATES)
            allowed.difference_update(GIT_DELIVERY_TOOLS)
            allowed = {name for name in allowed if not name.startswith("mcp__")}
        return tuple(sorted(allowed))

    def check_tool(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        *,
        exception: PermissionDecision | None = None,
    ) -> None:
        """Check concrete file and argv arguments before approval or execution."""
        if not self.active:
            return
        if self.policy["rules_status"] == "invalid_blocked" and (
            tool_name in _LOCAL_PERMISSION_TOOLS or tool_name.startswith("mcp__")
        ):
            self.rules.check_path(self.workspace, "access")
        if tool_name in SIMULATABLE_PERMISSION_TOOLS:
            check_permission_tool(
                self.rules,
                self.workspace,
                tool_name,
                arguments,
                exception=exception,
            )
            return
        if self.path_restricted and (
            tool_name in _CODING_DELEGATES
            or tool_name in GIT_DELIVERY_TOOLS
            or tool_name.startswith("mcp__")
        ):
            raise PermissionRuleDenied(
                "Tool cannot be constrained by task path permissions",
                PermissionDecision(
                    code="tool_unavailable_under_path_rules",
                    scope="task",
                    category="tool",
                    operation="execute",
                ),
            )



class GlobalPermissionGuard:
    """Preflight the same global configuration rules enforced inside tools."""

    def __init__(
        self,
        workspace: str | Path,
        global_roots: list[str | Path],
        policy: dict[str, Any],
    ) -> None:
        self.workspace = Path(workspace).expanduser().resolve()
        self.policy = policy
        self.rules = PermissionRules.from_policy(policy, global_roots)

    def check_tool(self, tool_name: str, arguments: dict[str, Any]) -> None:
        managed_root_boundary = (
            self.policy.get("admin_policy", {}).get("status") == "active"
            and self.policy.get("admin_policy", {}).get("roots_restricted", False)
        )
        org_fail_closed = (
            (self.policy.get("org_policy") or {}).get("status")
            in ORG_FAIL_CLOSED_STATUSES
        )
        if self.policy.get("rules_status") == "invalid_blocked" and (
            tool_name in _LOCAL_PERMISSION_TOOLS or tool_name.startswith("mcp__")
        ):
            self.rules.check_path(self.workspace, "access")
        if org_fail_closed and (
            tool_name in _CODING_DELEGATES
            or tool_name in GIT_DELIVERY_TOOLS
            or tool_name == "run_project_command"
            or tool_name.startswith("mcp__")
        ):
            raise PermissionRuleDenied(
                "Tool is blocked while the organization policy is fail-closed",
                PermissionDecision(
                    code="org_policy_blocked",
                    scope="org",
                    category="tool",
                    operation="execute",
                ),
            )
        if managed_root_boundary and (
            tool_name in _CODING_DELEGATES
            or tool_name in GIT_DELIVERY_TOOLS
            or tool_name.startswith("mcp__")
        ):
            raise PermissionRuleDenied(
                "Tool cannot be constrained by managed path permissions",
                PermissionDecision(
                    code="tool_unavailable_under_path_rules",
                    scope="admin",
                    category="tool",
                    operation="execute",
                ),
            )
        if tool_name in SIMULATABLE_PERMISSION_TOOLS:
            check_permission_tool(
                self.rules,
                self.workspace,
                tool_name,
                arguments,
            )


def check_permission_tool(
    rules: PermissionRules,
    workspace: str | Path,
    tool_name: str,
    arguments: dict[str, Any],
    *,
    exception: PermissionDecision | None = None,
) -> None:
    """Apply deterministic path and argv rules to one concrete local tool call."""
    base = Path(workspace).expanduser().resolve()

    def check_path(supplied: str, operation: str) -> None:
        path = Path(supplied).expanduser()
        candidate = path if path.is_absolute() else base / path
        lexical = Path(os.path.abspath(candidate))
        resolved = candidate.resolve()
        rules.check_path(lexical, operation, exception=exception)
        rules.check_path(resolved, operation, exception=exception)

    if tool_name in _FILE_OPERATIONS:
        key, operation = _FILE_OPERATIONS[tool_name]
        check_path(str(arguments.get(key) or "."), operation)
        return
    if tool_name != "run_project_command":
        raise ValueError("Unsupported permission simulation tool")
    cwd = str(arguments.get("working_directory") or base)
    check_path(cwd, "execute")
    program = str(arguments.get("program") or "")
    raw_arguments = arguments.get("arguments") or []
    command_arguments = [str(item) for item in raw_arguments]
    rules.check_command(program, command_arguments, exception=exception)
    working_directory = Path(cwd).expanduser().resolve()
    for argument in command_arguments:
        candidate = argument.split("=", 1)[-1] if "=" in argument else argument
        candidate = candidate.removeprefix("@")
        if "://" in candidate:
            continue
        supplied = Path(candidate).expanduser()
        resolved_candidate = (
            supplied if supplied.is_absolute() else working_directory / supplied
        )
        looks_like_path = (
            supplied.is_absolute()
            or candidate.startswith((".", "~"))
            or "/" in candidate
            or "\\" in candidate
            or resolved_candidate.exists()
        )
        if looks_like_path:
            check_path(str(resolved_candidate), "execute")

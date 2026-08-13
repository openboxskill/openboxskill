"""Side-effect-free evaluation of configured permission rules."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from capabilities.permission_rules import PermissionRuleDenied
from capabilities.task_permissions import (
    EXCEPTION_ELIGIBLE_CODES,
    SIMULATABLE_PERMISSION_TOOLS,
    GlobalPermissionGuard,
    TaskPermissionGuard,
)


def simulation_arguments(
    tool_name: str,
    *,
    path: str | None = None,
    program: str | None = None,
    arguments: list[str] | None = None,
    working_directory: str | None = None,
) -> dict[str, Any]:
    """Build only the permission-relevant arguments for one supported tool."""
    if tool_name not in SIMULATABLE_PERMISSION_TOOLS:
        raise ValueError("Unsupported permission simulation tool")
    if tool_name == "run_project_command":
        normalized_program = str(program or "").strip()
        normalized_arguments = [str(item) for item in (arguments or [])]
        normalized_cwd = str(working_directory or "").strip()
        if not normalized_program:
            raise ValueError("Command simulation requires a program")
        if any(character in normalized_program for character in ("\0", "\r", "\n")):
            raise ValueError("Command simulation program is invalid")
        if any(
            len(item) > 2_000
            or any(character in item for character in ("\0", "\r", "\n"))
            for item in normalized_arguments
        ):
            raise ValueError("Command simulation argument is invalid")
        if any(character in normalized_cwd for character in ("\0", "\r", "\n")):
            raise ValueError("Command simulation directory is invalid")
        return {
            "program": normalized_program,
            "arguments": normalized_arguments,
            **({"working_directory": normalized_cwd} if normalized_cwd else {}),
        }
    normalized_path = str(path or "").strip()
    if not normalized_path:
        raise ValueError("File simulation requires a path")
    if any(character in normalized_path for character in ("\0", "\r", "\n")):
        raise ValueError("File simulation path is invalid")
    key = "path" if tool_name == "delete_workspace_path" else "relative_path"
    return {key: normalized_path}


def simulate_permission_call(
    *,
    workspace: str | Path,
    global_roots: list[str | Path],
    global_policy: dict[str, Any],
    task_policy: dict[str, Any] | None,
    tool_name: str,
    arguments: dict[str, Any],
    root_aliases: list[tuple[str | Path, str | Path]] | None = None,
) -> dict[str, Any]:
    """Evaluate the same task/global configuration rules without execution."""
    task_guard = TaskPermissionGuard(
        workspace,
        global_roots,
        task_policy,
        root_aliases=root_aliases,
    )
    global_guard = GlobalPermissionGuard(workspace, global_roots, global_policy)
    decisions: list[dict[str, Any]] = []
    try:
        task_guard.check_tool(tool_name, arguments)
    except PermissionRuleDenied as exc:
        decisions.append(exc.decision.to_dict())
        eligible = (
            exc.decision.scope == "task"
            and exc.decision.code in EXCEPTION_ELIGIBLE_CODES
        )
        if eligible:
            try:
                task_guard.check_tool(
                    tool_name,
                    arguments,
                    exception=exc.decision,
                )
                global_guard.check_tool(tool_name, arguments)
            except PermissionRuleDenied as deeper:
                decisions.append(deeper.decision.to_dict())
                eligible = False
        return {
            "allowed": False,
            "decision": decisions[-1],
            "decisions": decisions,
            "exception_eligible": eligible,
        }
    try:
        global_guard.check_tool(tool_name, arguments)
    except PermissionRuleDenied as exc:
        decision = exc.decision.to_dict()
        return {
            "allowed": False,
            "decision": decision,
            "decisions": [decision],
            "exception_eligible": False,
        }
    return {
        "allowed": True,
        "decision": None,
        "decisions": [],
        "exception_eligible": False,
    }

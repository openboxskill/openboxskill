from pathlib import Path

import pytest

from capabilities.permission_rules import PermissionRuleDenied
from capabilities.task_permissions import (
    TaskPermissionGuard,
    load_task_permission_policy,
    normalize_task_permission_policy,
)


def test_task_roots_must_be_a_subset_of_global_authority(tmp_path: Path):
    project = tmp_path / "project"
    project.mkdir()
    child = project / "child"
    child.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()

    policy = normalize_task_permission_policy({"roots": [str(child)]}, [project])

    assert policy["roots"] == [str(child.resolve())]
    with pytest.raises(ValueError, match="outside global authorization"):
        normalize_task_permission_policy({"roots": [str(outside)]}, [project])


def test_invalid_persisted_task_policy_fails_closed(tmp_path: Path):
    policy = load_task_permission_policy(
        {"denied_paths": ["../escape"]},
        [tmp_path],
    )
    guard = TaskPermissionGuard(tmp_path, [tmp_path], policy)

    assert policy["rules_status"] == "invalid_blocked"
    with pytest.raises(PermissionRuleDenied) as denied:
        guard.check_tool("read_workspace_file", {"relative_path": "README.md"})
    assert denied.value.decision.code == "permission_policy_invalid"


def test_task_path_rules_filter_unbounded_tools_but_keep_exact_command_gate(
    tmp_path: Path,
):
    guard = TaskPermissionGuard(
        tmp_path,
        [tmp_path],
        {"denied_paths": ["private/**"]},
    )
    restricted = guard.restrict_tool_names(
        (
            "read_workspace_file",
            "run_project_command",
            "delegate_to_codex",
            "get_managed_worktree_diff",
            "mcp__files__read",
        )
    )

    assert restricted == ("read_workspace_file", "run_project_command")


def test_task_exception_ignores_only_the_exact_matched_rule(tmp_path: Path):
    private = tmp_path / "private"
    private.mkdir()
    guard = TaskPermissionGuard(
        tmp_path,
        [tmp_path],
        {
            "denied_paths": ["private/**"],
            "read_only_paths": ["private/**"],
        },
    )
    arguments = {"relative_path": "private/data.txt"}

    with pytest.raises(PermissionRuleDenied) as first:
        guard.check_tool("write_workspace_file", arguments)
    assert first.value.decision.code == "path_denied"
    with pytest.raises(PermissionRuleDenied) as second:
        guard.check_tool(
            "write_workspace_file",
            arguments,
            exception=first.value.decision,
        )
    assert second.value.decision.code == "path_read_only"


def test_task_command_without_allowlist_can_request_an_exact_exception(tmp_path: Path):
    guard = TaskPermissionGuard(
        tmp_path,
        [tmp_path],
        {"denied_paths": ["private/**"]},
    )
    arguments = {"program": "python", "arguments": ["-m", "pytest"]}

    with pytest.raises(PermissionRuleDenied) as denied:
        guard.check_tool("run_project_command", arguments)
    assert denied.value.decision.code == "command_allowlist_required"
    guard.check_tool(
        "run_project_command",
        arguments,
        exception=denied.value.decision,
    )


def test_task_file_guard_checks_lexical_and_resolved_paths(tmp_path: Path):
    public = tmp_path / "public"
    public.mkdir()
    target = public / "visible.txt"
    target.write_text("visible", encoding="utf-8")
    private = tmp_path / "private"
    private.mkdir()
    alias = private / "alias.txt"
    try:
        alias.symlink_to(target)
    except OSError:
        pytest.skip("Symlink creation is unavailable on this platform")
    guard = TaskPermissionGuard(
        tmp_path,
        [tmp_path],
        {"denied_paths": ["private/**"]},
    )

    with pytest.raises(PermissionRuleDenied) as denied:
        guard.check_tool(
            "read_workspace_file",
            {"relative_path": "private/alias.txt"},
        )
    assert denied.value.decision.scope == "task"
    assert denied.value.decision.code == "path_denied"


def test_task_command_rules_intersect_without_widening_global_mode(tmp_path: Path):
    tests = tmp_path / "tests"
    tests.mkdir()
    private = tmp_path / "private"
    private.mkdir()
    guard = TaskPermissionGuard(
        tmp_path,
        [tmp_path],
        {
            "read_only_paths": ["private/**"],
            "allowed_commands": [["python", "-m", "pytest"]],
            "denied_commands": [["python", "-m", "pytest", "private"]],
        },
    )
    restricted = guard.restrict_tool_names(("run_project_command",))

    assert restricted == ("run_project_command",)
    guard.check_tool(
        "run_project_command",
        {"program": "python", "arguments": ["-m", "pytest", "tests"]},
    )
    with pytest.raises(PermissionRuleDenied) as denied:
        guard.check_tool(
            "run_project_command",
            {"program": "python", "arguments": ["-m", "pytest", "private"]},
        )
    assert denied.value.decision.code == "command_denied"


def test_task_selected_root_maps_to_its_managed_worktree_alias(tmp_path: Path):
    source = tmp_path / "source"
    source.mkdir()
    selected = source / "package"
    selected.mkdir()
    managed = tmp_path / "managed"
    worktree = managed / "task-copy"
    mirrored = worktree / "package"
    mirrored.mkdir(parents=True)
    (mirrored / "module.py").write_text("pass\n", encoding="utf-8")
    guard = TaskPermissionGuard(
        source,
        [source, managed],
        {"roots": [str(selected)]},
        root_aliases=[(source, worktree)],
    )

    guard.check_tool(
        "read_workspace_file",
        {"relative_path": str(mirrored / "module.py")},
    )
    with pytest.raises(PermissionRuleDenied) as denied:
        guard.check_tool(
            "read_workspace_file",
            {"relative_path": str(worktree / "outside.py")},
        )
    assert denied.value.decision.code == "path_outside_roots"

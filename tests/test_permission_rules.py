from pathlib import Path

import pytest

from capabilities.permission_rules import PermissionRuleDenied, PermissionRules


def test_path_rules_are_root_relative_and_deny_wins(tmp_path: Path):
    private = tmp_path / "private"
    private.mkdir()
    published = tmp_path / "docs" / "published"
    published.mkdir(parents=True)
    rules = PermissionRules(
        [tmp_path],
        denied_paths=["private/**"],
        read_only_paths=["docs/published/**"],
    )

    with pytest.raises(PermissionRuleDenied, match="private/token.txt") as denied:
        rules.check_path(private / "token.txt", "read")
    assert denied.value.decision.code == "path_denied"
    assert denied.value.decision.rule_sha256
    assert "private/**" not in str(denied.value)
    rules.check_path(published / "guide.md", "read")
    with pytest.raises(PermissionRuleDenied, match="Read-only"):
        rules.check_path(published / "guide.md", "write")


def test_command_rules_use_exact_argv_prefix_and_deny_wins(tmp_path: Path):
    rules = PermissionRules(
        [tmp_path],
        allowed_commands=[["python", "-m", "pytest"]],
        denied_commands=[["python", "-m", "pytest", "private"]],
    )

    rules.check_command("python", ["-m", "pytest", "tests"])
    with pytest.raises(PermissionRuleDenied, match="denied"):
        rules.check_command("python", ["-m", "pytest", "private"])
    with pytest.raises(PermissionRuleDenied, match="allowlist"):
        rules.check_command("python3", ["-m", "pytest"])


def test_path_restrictions_disable_commands_without_explicit_allowlist(tmp_path: Path):
    rules = PermissionRules([tmp_path], read_only_paths=["docs/**"])

    with pytest.raises(PermissionRuleDenied, match="disabled"):
        rules.check_command("git", ["status"])


def test_invalid_policy_fails_closed_for_paths_and_commands(tmp_path: Path):
    rules = PermissionRules.from_policy(
        {"rules_status": "invalid_blocked"},
        [tmp_path],
    )

    with pytest.raises(PermissionRuleDenied, match="invalid"):
        rules.check_path(tmp_path / "readme.md", "read")
    with pytest.raises(PermissionRuleDenied, match="invalid"):
        rules.check_command("git", ["status"])

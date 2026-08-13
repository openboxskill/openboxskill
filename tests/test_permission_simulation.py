from pathlib import Path

from capabilities.permission_simulation import (
    simulate_permission_call,
    simulation_arguments,
)


def test_permission_simulation_reports_exact_task_exception_candidate(tmp_path: Path):
    result = simulate_permission_call(
        workspace=tmp_path,
        global_roots=[tmp_path],
        global_policy={},
        task_policy={"denied_paths": ["private/**"]},
        tool_name="read_workspace_file",
        arguments=simulation_arguments(
            "read_workspace_file",
            path="private/data.txt",
        ),
    )

    assert result["allowed"] is False
    assert result["decision"]["scope"] == "task"
    assert result["decision"]["code"] == "path_denied"
    assert result["exception_eligible"] is True
    assert "private/**" not in str(result)


def test_permission_simulation_never_offers_exception_for_global_denial(tmp_path: Path):
    result = simulate_permission_call(
        workspace=tmp_path,
        global_roots=[tmp_path],
        global_policy={"denied_paths": ["private/**"]},
        task_policy={"denied_paths": ["private/**"]},
        tool_name="read_workspace_file",
        arguments={"relative_path": "private/data.txt"},
    )

    assert result["allowed"] is False
    assert result["decision"]["scope"] == "global"
    assert result["exception_eligible"] is False
    assert [item["scope"] for item in result["decisions"]] == ["task", "global"]


def test_permission_simulation_allows_configured_command_without_execution(
    tmp_path: Path,
):
    result = simulate_permission_call(
        workspace=tmp_path,
        global_roots=[tmp_path],
        global_policy={"allowed_commands": [["python", "-m", "pytest"]]},
        task_policy={"allowed_commands": [["python", "-m", "pytest"]]},
        tool_name="run_project_command",
        arguments=simulation_arguments(
            "run_project_command",
            program="python",
            arguments=["-m", "pytest", "tests"],
        ),
    )

    assert result == {
        "allowed": True,
        "decision": None,
        "decisions": [],
        "exception_eligible": False,
    }

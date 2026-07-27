from pathlib import Path
from unittest.mock import patch

from tools.kimi_tool import KimiCodeTool


def _completed(stdout: str = "OK"):
    return type(
        "Completed",
        (),
        {"returncode": 0, "stdout": stdout, "stderr": ""},
    )()


@patch("tools.kimi_tool.shutil.which", return_value="kimi")
@patch("tools.kimi_tool.subprocess.run")
def test_kimi_defaults_to_cli_permission_mode(run, _which, tmp_path: Path):
    run.return_value = _completed()

    result = KimiCodeTool(tmp_path).execute("inspect this project")

    command = run.call_args.args[0]
    kwargs = run.call_args.kwargs
    assert "--plan" not in command
    assert "--auto" not in command
    assert "--yolo" not in command
    assert command[command.index("--prompt") + 1].startswith("这是只读分析任务。")
    assert kwargs["encoding"] == "utf-8"
    assert kwargs["errors"] == "replace"
    assert result == "exit_code=0\nOK"


@patch("tools.kimi_tool.shutil.which", return_value="kimi")
@patch("tools.kimi_tool.subprocess.run")
def test_kimi_prompt_mode_allows_explicit_edits_without_conflicting_flags(
    run, _which, tmp_path: Path
):
    run.return_value = _completed()

    KimiCodeTool(tmp_path, model="kimi-model").execute(
        "update the file",
        allow_edits=True,
    )

    command = run.call_args.args[0]
    prompt = command[command.index("--prompt") + 1]
    assert prompt == "update the file"
    assert "--auto" not in command
    assert "--plan" not in command
    assert "--yolo" not in command
    assert command[-2:] == ["--model", "kimi-model"]


@patch("tools.kimi_tool.shutil.which", return_value="kimi")
@patch("tools.kimi_tool.subprocess.run")
def test_kimi_handles_missing_output_streams(run, _which, tmp_path: Path):
    run.return_value = type(
        "Completed",
        (),
        {"returncode": 1, "stdout": None, "stderr": None},
    )()

    result = KimiCodeTool(tmp_path).execute("inspect this project")

    assert result == "exit_code=1\n"

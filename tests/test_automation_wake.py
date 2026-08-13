from __future__ import annotations

import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest

from core.automation_wake import AutomationWakeError, WindowsAutomationWake


def completed(arguments, returncode=0, stdout="", stderr=""):
    return subprocess.CompletedProcess(arguments, returncode, stdout, stderr)


def task_xml(executable: Path, arguments: str, *, wake="true", enabled="true"):
    return f'''<?xml version="1.0"?>
<Task xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <Triggers><LogonTrigger><Enabled>true</Enabled></LogonTrigger><TimeTrigger><StartBoundary>2026-08-13T01:00:00+08:00</StartBoundary></TimeTrigger></Triggers>
  <Settings><WakeToRun>{wake}</WakeToRun><Enabled>{enabled}</Enabled></Settings>
  <Actions><Exec><Command>{executable}</Command><Arguments>{arguments}</Arguments></Exec></Actions>
</Task>'''


def test_status_is_explicitly_unsupported_off_windows(tmp_path):
    wake = WindowsAutomationWake(tmp_path, platform="linux")

    assert wake.status() == {
        "supported": False,
        "enabled": False,
        "state": "unsupported",
        "task_name": "Bigbox AI Agent Automation Wake",
        "next_wake_at": None,
        "wake_to_run": False,
        "command_matches": False,
        "reason_code": "windows_only",
        "last_refresh_error": None,
    }
    with pytest.raises(AutomationWakeError, match="only supported on Windows"):
        wake.set_enabled(True)


def test_source_registration_contains_no_automation_or_project_payload(tmp_path):
    calls = []
    executable = tmp_path / "python.exe"

    def runner(arguments, **kwargs):
        calls.append((arguments, kwargs))
        if "/Query" in arguments:
            return completed(
                arguments,
                stdout=task_xml(executable, f'"{tmp_path / "main.py"}" --automation-worker'),
            )
        xml_path = Path(arguments[arguments.index("/XML") + 1])
        xml = xml_path.read_text(encoding="utf-16")
        assert "--automation-worker" in xml
        assert "WakeToRun>true" in xml
        assert "LeastPrivilege" in xml
        assert "IgnoreNew" in xml
        assert "<LogonTrigger>" in xml
        assert "<TimeTrigger>" in xml
        assert "<Repetition>" not in xml
        assert "prompt" not in xml.casefold()
        assert "automation_id" not in xml
        return completed(arguments)

    wake = WindowsAutomationWake(
        tmp_path,
        executable=executable,
        frozen=False,
        runner=runner,
        platform="win32",
    )

    status = wake.set_enabled(
        True, next_wake_at=datetime(2026, 8, 13, 1, 0, tzinfo=UTC)
    )

    assert status["enabled"] is True
    assert status["command_matches"] is True
    assert status["next_wake_at"] == "2026-08-13T01:00:00+08:00"
    assert calls[0][0][:4] == [
        "schtasks.exe", "/Create", "/TN", "Bigbox AI Agent Automation Wake"
    ]


def test_registration_failure_is_reported_and_temp_xml_is_removed(tmp_path):
    created_xml = None

    def runner(arguments, **_kwargs):
        nonlocal created_xml
        if "/Create" in arguments:
            created_xml = Path(arguments[arguments.index("/XML") + 1])
            assert created_xml.is_file()
            return completed(arguments, returncode=1, stderr="Access is denied")
        return completed(arguments, returncode=1)

    wake = WindowsAutomationWake(
        tmp_path, runner=runner, platform="win32", frozen=True
    )

    with pytest.raises(AutomationWakeError, match="Access is denied"):
        wake.set_enabled(True)
    assert created_xml is not None and not created_xml.exists()


def test_drifted_task_is_not_reported_as_enabled(tmp_path):
    executable = tmp_path / "Bigbox.exe"
    wake = WindowsAutomationWake(
        tmp_path,
        executable=executable,
        frozen=True,
        platform="win32",
        runner=lambda arguments, **_kwargs: completed(
            arguments,
            stdout=task_xml(executable, "--different-worker", wake="false"),
        ),
    )

    status = wake.status()

    assert status["enabled"] is False
    assert status["state"] == "drifted"
    assert status["reason_code"] == "task_definition_drifted"


def test_exported_xml_without_settings_enabled_is_still_enabled(tmp_path):
    # schtasks omits Settings/Enabled on export when it holds the schema
    # default (true); treating the absence as disabled misreports drift.
    executable = tmp_path / "Bigbox.exe"
    exported = f'''<?xml version="1.0"?>
<Task xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <Triggers><LogonTrigger /><TimeTrigger><StartBoundary>2026-08-13T01:00:00+08:00</StartBoundary></TimeTrigger></Triggers>
  <Settings><WakeToRun>true</WakeToRun></Settings>
  <Actions><Exec><Command>{executable}</Command><Arguments>--automation-worker</Arguments></Exec></Actions>
</Task>'''
    wake = WindowsAutomationWake(
        tmp_path,
        executable=executable,
        frozen=True,
        platform="win32",
        runner=lambda arguments, **_kwargs: completed(arguments, stdout=exported),
    )

    status = wake.status()

    assert status["enabled"] is True
    assert status["state"] == "registered"
    assert status["command_matches"] is True


def test_delete_is_idempotent_when_task_does_not_exist(tmp_path):
    calls = []

    def runner(arguments, **_kwargs):
        calls.append(arguments)
        return completed(arguments, returncode=1, stderr="not found")

    wake = WindowsAutomationWake(tmp_path, runner=runner, platform="win32")

    status = wake.set_enabled(False)

    assert status["state"] == "not_registered"
    assert calls[0][1] == "/Delete"


def test_enabled_task_without_due_work_uses_logon_only(tmp_path):
    executable = tmp_path / "Bigbox.exe"
    observed = {}

    def runner(arguments, **_kwargs):
        if "/Query" in arguments:
            return completed(arguments, stdout=task_xml(executable, "--automation-worker"))
        xml_path = Path(arguments[arguments.index("/XML") + 1])
        observed["xml"] = xml_path.read_text(encoding="utf-16")
        return completed(arguments)

    wake = WindowsAutomationWake(
        tmp_path, executable=executable, frozen=True, runner=runner, platform="win32"
    )

    wake.set_enabled(True, next_wake_at=None)

    assert "<LogonTrigger>" in observed["xml"]
    assert "<TimeTrigger>" not in observed["xml"]


def test_reconcile_failure_is_recorded_without_raising(tmp_path):
    executable = tmp_path / "Bigbox.exe"
    valid_xml = task_xml(executable, "--automation-worker")

    def runner(arguments, **_kwargs):
        if "/Query" in arguments:
            return completed(arguments, stdout=valid_xml)
        return completed(arguments, returncode=1, stderr="Task Scheduler unavailable")

    wake = WindowsAutomationWake(
        tmp_path, executable=executable, frozen=True, runner=runner, platform="win32"
    )

    status = wake.reconcile(datetime(2026, 8, 13, 1, 0, tzinfo=UTC))

    assert status["enabled"] is True
    assert status["last_refresh_error"] == "Task Scheduler unavailable"
    assert wake.status()["last_refresh_error"] == "Task Scheduler unavailable"


def test_reconcile_success_clears_recorded_error(tmp_path):
    executable = tmp_path / "Bigbox.exe"
    valid_xml = task_xml(executable, "--automation-worker")
    failures = {"count": 1}

    def runner(arguments, **_kwargs):
        if "/Query" in arguments:
            return completed(arguments, stdout=valid_xml)
        if failures["count"]:
            failures["count"] -= 1
            return completed(arguments, returncode=1, stderr="Access is denied")
        return completed(arguments)

    wake = WindowsAutomationWake(
        tmp_path, executable=executable, frozen=True, runner=runner, platform="win32"
    )

    failed = wake.reconcile(datetime(2026, 8, 13, 1, 0, tzinfo=UTC))
    assert failed["last_refresh_error"] == "Access is denied"

    refreshed = wake.reconcile(datetime(2026, 8, 13, 2, 0, tzinfo=UTC))
    assert refreshed["last_refresh_error"] is None
    assert wake.status()["last_refresh_error"] is None


def test_reconcile_does_not_touch_unregistered_task(tmp_path):
    calls = []

    def runner(arguments, **_kwargs):
        calls.append(arguments)
        return completed(arguments, returncode=1, stderr="not found")

    wake = WindowsAutomationWake(tmp_path, runner=runner, platform="win32", frozen=True)

    status = wake.reconcile(datetime(2026, 8, 13, 1, 0, tzinfo=UTC))

    assert status["state"] == "not_registered"
    assert all("/Create" not in call for call in calls)

"""Windows Task Scheduler bridge that only wakes Bigbox's durable scheduler."""

from __future__ import annotations

import hashlib
import logging
import os
import subprocess
import sys
import tempfile
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from xml.etree import ElementTree
from xml.sax.saxutils import escape

TASK_NAME = "Bigbox AI Agent Automation Wake"
TASK_NAMESPACE = "http://schemas.microsoft.com/windows/2004/02/mit/task"

logger = logging.getLogger(__name__)


class AutomationWakeError(RuntimeError):
    """Registration failed without changing Bigbox's own Automation state."""


def earliest_wake_at(*candidates: datetime | None) -> datetime | None:
    """Return the earliest durable wake across Automation and Goal schedules.

    ``None`` means no timed work remains, so the OS task keeps only its
    LogonTrigger. Naive candidates are treated as UTC for comparison.
    """
    present = [
        (
            candidate.replace(tzinfo=UTC)
            if candidate.tzinfo is None
            else candidate
        )
        for candidate in candidates
        if candidate is not None
    ]
    return min(present) if present else None


@dataclass(frozen=True, slots=True)
class AutomationWakeStatus:
    supported: bool
    enabled: bool
    state: str
    task_name: str
    next_wake_at: str | None
    wake_to_run: bool
    command_matches: bool
    reason_code: str
    last_refresh_error: str | None = None

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


class WindowsAutomationWake:
    """Idempotently register one content-free per-user wake trigger."""

    def __init__(
        self,
        workspace: str | Path,
        *,
        executable: str | Path | None = None,
        frozen: bool | None = None,
        runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
        platform: str | None = None,
    ) -> None:
        self.workspace = Path(workspace).resolve()
        self.executable = Path(executable or sys.executable).resolve()
        self.frozen = bool(getattr(sys, "frozen", False) if frozen is None else frozen)
        self.runner = runner
        self.platform = platform or sys.platform
        self._last_refresh_error: str | None = None

    @property
    def arguments(self) -> str:
        if self.frozen:
            return "--automation-worker"
        main = self.workspace / "main.py"
        return f'"{main}" --automation-worker'

    @property
    def command_fingerprint(self) -> str:
        canonical = f"{self.executable}\0{self.arguments}\0{self.workspace}"
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:24]

    def status(self) -> dict[str, object]:
        if self.platform != "win32":
            return AutomationWakeStatus(
                False, False, "unsupported", TASK_NAME, None,
                False, False, "windows_only",
                last_refresh_error=self._last_refresh_error,
            ).to_dict()
        result = self._run("/Query", "/TN", TASK_NAME, "/XML")
        if result.returncode != 0:
            return AutomationWakeStatus(
                True, False, "not_registered", TASK_NAME, None,
                False, False, "task_not_found",
                last_refresh_error=self._last_refresh_error,
            ).to_dict()
        try:
            root = ElementTree.fromstring(result.stdout.lstrip("\ufeff"))
            ns = {"t": TASK_NAMESPACE}
            command = root.findtext(".//t:Exec/t:Command", default="", namespaces=ns)
            arguments = root.findtext(".//t:Exec/t:Arguments", default="", namespaces=ns)
            wake = root.findtext(".//t:Settings/t:WakeToRun", default="false", namespaces=ns)
            # schtasks omits Settings/Enabled on export when it holds the
            # schema default (true), so an absent element means enabled.
            enabled = root.findtext(".//t:Settings/t:Enabled", default="true", namespaces=ns)
            next_wake = root.findtext(
                ".//t:TimeTrigger/t:StartBoundary", default="", namespaces=ns
            ) or None
        except ElementTree.ParseError:
            return AutomationWakeStatus(
                True, False, "invalid", TASK_NAME, None,
                False, False, "task_xml_invalid",
                last_refresh_error=self._last_refresh_error,
            ).to_dict()
        matches = (
            Path(command).resolve() == self.executable
            and arguments.strip() == self.arguments
        )
        active = enabled.casefold() == "true"
        wake_enabled = wake.casefold() == "true"
        valid = active and wake_enabled and matches
        return AutomationWakeStatus(
            True,
            valid,
            "registered" if valid else "drifted",
            TASK_NAME,
            next_wake,
            wake_enabled,
            matches,
            "registered" if valid else "task_definition_drifted",
            last_refresh_error=self._last_refresh_error,
        ).to_dict()

    def set_enabled(
        self,
        enabled: bool,
        *,
        next_wake_at: datetime | None = None,
    ) -> dict[str, object]:
        if self.platform != "win32":
            raise AutomationWakeError("System wake registration is only supported on Windows")
        if not enabled:
            result = self._run("/Delete", "/TN", TASK_NAME, "/F")
            if result.returncode != 0 and self.status()["state"] != "not_registered":
                raise AutomationWakeError(self._error(result, "Unable to remove wake task"))
            self._last_refresh_error = None
            return self.status()
        xml = self._task_xml(next_wake_at)
        temporary: Path | None = None
        try:
            descriptor, name = tempfile.mkstemp(prefix="bigbox-wake-", suffix=".xml")
            os.close(descriptor)
            temporary = Path(name)
            temporary.write_text(xml, encoding="utf-16")
            result = self._run("/Create", "/TN", TASK_NAME, "/XML", str(temporary), "/F")
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
        if result.returncode != 0:
            raise AutomationWakeError(self._error(result, "Unable to register wake task"))
        self._last_refresh_error = None
        status = self.status()
        if not status["enabled"]:
            raise AutomationWakeError("Windows accepted the task but its definition failed verification")
        return status

    def reconcile(self, next_wake_at: datetime | None) -> dict[str, object]:
        """Refresh an already enabled task after Bigbox schedule state changes.

        Automatic refresh failures are recorded as a safe diagnostic on the
        status instead of raising, so they can never rewrite Automation state
        or run outcomes; only explicit enable/disable raises.
        """
        current = self.status()
        if not current["enabled"]:
            return current
        try:
            return self.set_enabled(True, next_wake_at=next_wake_at)
        except AutomationWakeError as exc:
            self._last_refresh_error = str(exc)[:200]
            logger.warning("Automation OS wake refresh failed: %s", self._last_refresh_error)
            return self.status()

    def _run(self, *arguments: str) -> subprocess.CompletedProcess[str]:
        return self.runner(
            ["schtasks.exe", *arguments],
            capture_output=True,
            text=True,
            errors="replace",
            check=False,
            creationflags=(subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0),
        )

    @staticmethod
    def _error(result: subprocess.CompletedProcess[str], fallback: str) -> str:
        return (result.stderr or result.stdout or fallback).strip()[:500]

    def _task_xml(self, next_wake_at: datetime | None = None) -> str:
        start = (next_wake_at or datetime.now().astimezone() + timedelta(minutes=1))
        if start.tzinfo is None:
            start = start.astimezone()
        start = start.astimezone().replace(microsecond=0).isoformat()
        command = escape(str(self.executable))
        arguments = escape(self.arguments)
        workspace = escape(str(self.workspace))
        time_trigger = (
            f"<TimeTrigger><StartBoundary>{start}</StartBoundary><Enabled>true</Enabled></TimeTrigger>"
            if next_wake_at is not None
            else ""
        )
        return f'''<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.4" xmlns="{TASK_NAMESPACE}">
  <RegistrationInfo><Description>Wake Bigbox to claim durable due work.</Description></RegistrationInfo>
  <Triggers><LogonTrigger><Enabled>true</Enabled></LogonTrigger>{time_trigger}</Triggers>
  <Principals><Principal id="Author"><LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel></Principal></Principals>
  <Settings><MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy><DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries><StopIfGoingOnBatteries>false</StopIfGoingOnBatteries><StartWhenAvailable>true</StartWhenAvailable><RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable><WakeToRun>true</WakeToRun><ExecutionTimeLimit>PT12H</ExecutionTimeLimit><Enabled>true</Enabled></Settings>
  <Actions Context="Author"><Exec><Command>{command}</Command><Arguments>{arguments}</Arguments><WorkingDirectory>{workspace}</WorkingDirectory></Exec></Actions>
</Task>'''

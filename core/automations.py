"""Durable scheduled tasks, run history, retry state, and notifications."""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Lock
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from core.safety.trust import redact_data

MISSED_RUN_POLICIES = frozenset({"coalesce", "skip", "catch_up"})
logger = logging.getLogger(__name__)


class AutomationValidationError(ValueError):
    """Raised when a schedule cannot produce a safe next occurrence."""


class AutomationBusyError(RuntimeError):
    """Raised when destructive automation management races an active run."""


class AutomationThreadBusy(RuntimeError):
    """Signal a safe no-attempt deferral because the target task is occupied."""


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _parse_time(value: str) -> tuple[int, int]:
    try:
        hour_text, minute_text = value.split(":", 1)
        hour, minute = int(hour_text), int(minute_text)
    except (AttributeError, TypeError, ValueError) as exc:
        raise AutomationValidationError("Schedule time must use HH:MM") from exc
    if not 0 <= hour <= 23 or not 0 <= minute <= 59:
        raise AutomationValidationError("Schedule time must use HH:MM")
    return hour, minute


def next_occurrence(
    schedule: dict[str, Any],
    timezone: str,
    *,
    after: datetime,
) -> datetime | None:
    """Compute the first occurrence strictly after an aware timestamp."""
    try:
        zone = ZoneInfo(timezone)
    except ZoneInfoNotFoundError as exc:
        raise AutomationValidationError(f"Unknown timezone: {timezone}") from exc
    kind = str(schedule.get("kind") or "").strip().lower()
    after_utc = _utc(after)
    if kind == "once":
        raw = str(schedule.get("at") or "")
        try:
            occurrence = datetime.fromisoformat(raw)
        except ValueError as exc:
            raise AutomationValidationError("One-time schedule requires an ISO timestamp") from exc
        occurrence = _utc(occurrence)
        return occurrence if occurrence > after_utc else None
    if kind == "interval":
        try:
            every = int(schedule.get("every", 0))
        except (TypeError, ValueError) as exc:
            raise AutomationValidationError("Interval every must be an integer") from exc
        unit = str(schedule.get("unit") or "").lower()
        seconds_by_unit = {
            "minutes": 60,
            "hours": 3_600,
            "days": 86_400,
        }
        if every < 1 or every > 10_000 or unit not in seconds_by_unit:
            raise AutomationValidationError("Interval must use positive minutes, hours, or days")
        return after_utc + timedelta(seconds=every * seconds_by_unit[unit])
    if kind not in {"daily", "weekly"}:
        raise AutomationValidationError("Schedule kind must be once, interval, daily, or weekly")
    hour, minute = _parse_time(str(schedule.get("time") or ""))
    local_after = after_utc.astimezone(zone)
    weekdays = set(range(7))
    if kind == "weekly":
        try:
            weekdays = {int(day) for day in schedule.get("weekdays", [])}
        except (TypeError, ValueError) as exc:
            raise AutomationValidationError("Weekly weekdays must be integers from 0 to 6") from exc
        if not weekdays or any(day < 0 or day > 6 for day in weekdays):
            raise AutomationValidationError("Weekly weekdays must contain values from 0 to 6")
    for day_offset in range(8):
        date = (local_after + timedelta(days=day_offset)).date()
        if date.weekday() not in weekdays:
            continue
        candidate = datetime(date.year, date.month, date.day, hour, minute, tzinfo=zone)
        if candidate.astimezone(UTC) > after_utc:
            return candidate.astimezone(UTC)
    raise AutomationValidationError("Schedule did not produce a next occurrence")


def _missed_policy(
    policy: str, grace_seconds: int, max_catch_up_runs: int
) -> tuple[str, int, int]:
    normalized = str(policy or "").strip().lower()
    if normalized not in MISSED_RUN_POLICIES:
        raise AutomationValidationError(
            "Missed run policy must be coalesce, skip, or catch_up"
        )
    if not isinstance(grace_seconds, int) or not 0 <= grace_seconds <= 604_800:
        raise AutomationValidationError(
            "Missed run grace must be between 0 and 604800 seconds"
        )
    if not isinstance(max_catch_up_runs, int) or not 1 <= max_catch_up_runs <= 20:
        raise AutomationValidationError("Catch-up run limit must be between 1 and 20")
    return normalized, grace_seconds, max_catch_up_runs


def _due_occurrences(
    schedule: dict[str, Any],
    timezone: str,
    *,
    first: datetime,
    through: datetime,
    limit: int = 10_000,
) -> tuple[list[datetime], datetime | None]:
    """Return every due occurrence and the first future boundary."""
    current = _utc(first)
    end = _utc(through)
    due: list[datetime] = []
    while current <= end:
        due.append(current)
        if len(due) > limit:
            raise AutomationValidationError(
                f"Missed occurrence count exceeds the supported limit of {limit}"
            )
        following = next_occurrence(schedule, timezone, after=current)
        if following is None:
            return due, None
        current = following
    return due, current


class AutomationStore:
    """Atomic schedule claims with bounded retry and recent-run audit."""

    def __init__(self, path: str | Path, *, retry_delay_seconds: int = 60) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.retry_delay_seconds = max(1, retry_delay_seconds)
        self._lock = Lock()
        self._connection = sqlite3.connect(self.path, check_same_thread=False)
        self._connection.row_factory = sqlite3.Row
        self._initialize()

    def _initialize(self) -> None:
        with self._connection:
            self._connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS automations (
                    automation_id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    prompt TEXT NOT NULL,
                    thread_id TEXT NOT NULL,
                    project_context_json TEXT NOT NULL,
                    schedule_json TEXT NOT NULL,
                    timezone TEXT NOT NULL,
                    status TEXT NOT NULL,
                    next_run_at TEXT,
                    deferred_next_run_at TEXT,
                    pending_execution_id TEXT,
                    last_run_at TEXT,
                    retry_count INTEGER NOT NULL DEFAULT 0,
                    max_retries INTEGER NOT NULL DEFAULT 2,
                    run_in_worktree INTEGER NOT NULL DEFAULT 0,
                    missed_run_policy TEXT NOT NULL DEFAULT 'coalesce',
                    missed_grace_seconds INTEGER NOT NULL DEFAULT 300,
                    max_catch_up_runs INTEGER NOT NULL DEFAULT 3,
                    archive_on_success INTEGER NOT NULL DEFAULT 0,
                    pending_trigger_kind TEXT NOT NULL DEFAULT 'scheduled',
                    catch_up_batch_id TEXT,
                    catch_up_remaining INTEGER NOT NULL DEFAULT 0,
                    catch_up_future_at TEXT,
                    project_move_id TEXT,
                    project_move_source_project_id TEXT,
                    project_move_target_project_id TEXT,
                    project_move_previous_status TEXT,
                    project_move_prepared_at TEXT,
                    project_move_finalized_at TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS ix_automations_due
                ON automations(status, next_run_at);
                CREATE TABLE IF NOT EXISTS automation_runs (
                    run_id TEXT PRIMARY KEY,
                    execution_id TEXT,
                    automation_id TEXT NOT NULL,
                    thread_id TEXT NOT NULL,
                    scheduled_for TEXT NOT NULL,
                    attempt INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    started_at TEXT NOT NULL,
                    finished_at TEXT,
                    output_summary TEXT,
                    error TEXT,
                    missed_policy TEXT,
                    missed_count INTEGER NOT NULL DEFAULT 0,
                    missed_from TEXT,
                    missed_to TEXT,
                    missed_batch_id TEXT
                    , trigger_kind TEXT NOT NULL DEFAULT 'scheduled'
                    , archive_status TEXT NOT NULL DEFAULT 'not_requested'
                    , archive_error TEXT
                );
                CREATE INDEX IF NOT EXISTS ix_automation_runs_task
                ON automation_runs(automation_id, started_at DESC);
                CREATE TABLE IF NOT EXISTS notifications (
                    notification_id TEXT PRIMARY KEY,
                    automation_id TEXT NOT NULL,
                    run_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    body TEXT NOT NULL,
                    level TEXT NOT NULL,
                    read INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS ix_notifications_unread
                ON notifications(read, created_at DESC);
                """
            )
            automation_columns = {
                str(row["name"])
                for row in self._connection.execute("PRAGMA table_info(automations)")
            }
            if "pending_execution_id" not in automation_columns:
                self._connection.execute(
                    "ALTER TABLE automations ADD COLUMN pending_execution_id TEXT"
                )
            automation_migrations = {
                "missed_run_policy": "TEXT NOT NULL DEFAULT 'coalesce'",
                "missed_grace_seconds": "INTEGER NOT NULL DEFAULT 300",
                "max_catch_up_runs": "INTEGER NOT NULL DEFAULT 3",
                "catch_up_batch_id": "TEXT",
                "catch_up_remaining": "INTEGER NOT NULL DEFAULT 0",
                "catch_up_future_at": "TEXT",
                "project_move_id": "TEXT",
                "project_move_source_project_id": "TEXT",
                "project_move_target_project_id": "TEXT",
                "project_move_previous_status": "TEXT",
                "project_move_prepared_at": "TEXT",
                "project_move_finalized_at": "TEXT",
                "archive_on_success": "INTEGER NOT NULL DEFAULT 0",
                "pending_trigger_kind": "TEXT NOT NULL DEFAULT 'scheduled'",
            }
            for name, definition in automation_migrations.items():
                if name not in automation_columns:
                    self._connection.execute(
                        f"ALTER TABLE automations ADD COLUMN {name} {definition}"
                    )
            run_columns = {
                str(row["name"])
                for row in self._connection.execute("PRAGMA table_info(automation_runs)")
            }
            if "execution_id" not in run_columns:
                self._connection.execute(
                    "ALTER TABLE automation_runs ADD COLUMN execution_id TEXT"
                )
            run_migrations = {
                "missed_policy": "TEXT",
                "missed_count": "INTEGER NOT NULL DEFAULT 0",
                "missed_from": "TEXT",
                "missed_to": "TEXT",
                "missed_batch_id": "TEXT",
                "trigger_kind": "TEXT NOT NULL DEFAULT 'scheduled'",
                "archive_status": "TEXT NOT NULL DEFAULT 'not_requested'",
                "archive_error": "TEXT",
            }
            for name, definition in run_migrations.items():
                if name not in run_columns:
                    self._connection.execute(
                        f"ALTER TABLE automation_runs ADD COLUMN {name} {definition}"
                    )

    @staticmethod
    def _now() -> datetime:
        return datetime.now(UTC)

    @staticmethod
    def _iso(value: datetime) -> str:
        return _utc(value).isoformat()

    @staticmethod
    def _json(value: Any) -> str:
        return json.dumps(redact_data(value), ensure_ascii=False, separators=(",", ":"))

    def create(
        self,
        *,
        name: str,
        prompt: str,
        thread_id: str,
        schedule: dict[str, Any],
        timezone: str,
        project_context: dict[str, Any] | None = None,
        max_retries: int = 2,
        run_in_worktree: bool = False,
        missed_run_policy: str = "coalesce",
        missed_grace_seconds: int = 300,
        max_catch_up_runs: int = 3,
        archive_on_success: bool = False,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        name, prompt, thread_id = name.strip(), prompt.strip(), thread_id.strip()
        if not name or len(name) > 120:
            raise AutomationValidationError("Automation name must contain 1 to 120 characters")
        if not prompt or len(prompt) > 20_000:
            raise AutomationValidationError("Automation prompt must contain 1 to 20000 characters")
        if not thread_id or len(thread_id) > 200:
            raise AutomationValidationError("Automation thread ID is required")
        if max_retries < 0 or max_retries > 5:
            raise AutomationValidationError("Automation max retries must be between 0 and 5")
        missed_run_policy, missed_grace_seconds, max_catch_up_runs = _missed_policy(
            missed_run_policy, missed_grace_seconds, max_catch_up_runs
        )
        current = _utc(now or self._now())
        next_run = next_occurrence(schedule, timezone, after=current)
        if next_run is None:
            raise AutomationValidationError("Schedule must have a future occurrence")
        automation_id = f"automation_{uuid4().hex}"
        timestamp = self._iso(current)
        with self._lock, self._connection:
            self._connection.execute(
                """
                INSERT INTO automations (
                    automation_id, name, prompt, thread_id, project_context_json,
                    schedule_json, timezone, status, next_run_at, max_retries,
                    run_in_worktree, missed_run_policy, missed_grace_seconds,
                    max_catch_up_runs, created_at, updated_at
                    , archive_on_success
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'active', ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    automation_id, name, prompt, thread_id,
                    self._json(project_context or {}), self._json(schedule), timezone,
                    self._iso(next_run), max_retries, int(run_in_worktree),
                    missed_run_policy, missed_grace_seconds, max_catch_up_runs,
                    timestamp, timestamp, int(archive_on_success),
                ),
            )
            return self._automation(self._automation_row(automation_id))

    def list(self, *, include_completed: bool = True) -> list[dict[str, Any]]:
        with self._lock:
            condition = "" if include_completed else "WHERE status != 'completed'"
            rows = self._connection.execute(
                f"SELECT * FROM automations {condition} ORDER BY created_at DESC"
            ).fetchall()
        return [self._automation(row) for row in rows]

    def get(self, automation_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT * FROM automations WHERE automation_id = ?", (automation_id,)
            ).fetchone()
        return None if row is None else self._automation(row)

    def next_wake_at(self) -> datetime | None:
        """Return the earliest durable active occurrence for OS wake registration."""
        with self._lock:
            row = self._connection.execute(
                "SELECT MIN(next_run_at) AS next_run_at FROM automations "
                "WHERE status = 'active' AND next_run_at IS NOT NULL"
            ).fetchone()
        value = None if row is None else row["next_run_at"]
        return datetime.fromisoformat(value) if value else None

    def prepare_project_move(
        self,
        automation_id: str,
        *,
        move_id: str,
        source_project_id: str | None,
        target_project_id: str | None,
        project_context: dict[str, Any],
    ) -> tuple[dict[str, Any], bool]:
        """Pause and retarget one Automation with durable retry state."""
        with self._lock, self._connection:
            row = self._automation_row(automation_id)
            if row["project_move_id"] == move_id:
                if row["project_move_target_project_id"] != target_project_id:
                    raise AutomationValidationError(
                        "Automation project move ID targets a different project"
                    )
                return self._automation(row), False
            if row["pending_execution_id"] and row["next_run_at"] is None:
                raise AutomationBusyError("Running automation cannot change project")
            now = self._iso(self._now())
            previous_status = str(row["status"])
            prepared_status = "paused" if previous_status == "active" else previous_status
            self._connection.execute(
                """
                UPDATE automations SET project_context_json = ?, status = ?,
                    project_move_id = ?, project_move_source_project_id = ?,
                    project_move_target_project_id = ?,
                    project_move_previous_status = ?, project_move_prepared_at = ?,
                    project_move_finalized_at = NULL, updated_at = ?
                WHERE automation_id = ?
                """,
                (
                    self._json(project_context),
                    prepared_status,
                    move_id,
                    source_project_id,
                    target_project_id,
                    previous_status,
                    now,
                    now,
                    automation_id,
                ),
            )
            return self._automation(self._automation_row(automation_id)), True

    def finalize_project_move(self, move_id: str) -> list[dict[str, Any]]:
        """Restore pre-move enabled states for all prepared Automations."""
        current = self._now()
        now = self._iso(current)
        finalized: list[dict[str, Any]] = []
        with self._lock, self._connection:
            rows = self._connection.execute(
                "SELECT * FROM automations WHERE project_move_id = ? "
                "ORDER BY automation_id",
                (move_id,),
            ).fetchall()
            for row in rows:
                if row["project_move_finalized_at"]:
                    finalized.append(self._automation(row))
                    continue
                previous_status = str(row["project_move_previous_status"] or row["status"])
                status = previous_status
                next_run_at = row["next_run_at"]
                if previous_status == "active":
                    schedule = json.loads(row["schedule_json"])
                    occurrence = next_occurrence(schedule, row["timezone"], after=current)
                    status = "active" if occurrence is not None else "completed"
                    next_run_at = self._iso(occurrence) if occurrence is not None else None
                self._connection.execute(
                    "UPDATE automations SET status = ?, next_run_at = ?, "
                    "deferred_next_run_at = NULL, catch_up_batch_id = NULL, "
                    "catch_up_remaining = 0, catch_up_future_at = NULL, "
                    "project_move_finalized_at = ?, updated_at = ? "
                    "WHERE automation_id = ?",
                    (status, next_run_at, now, now, row["automation_id"]),
                )
                finalized.append(self._automation(self._automation_row(row["automation_id"])))
        return finalized

    def update(
        self,
        automation_id: str,
        *,
        name: str | None = None,
        prompt: str | None = None,
        schedule: dict[str, Any] | None = None,
        timezone: str | None = None,
        project_context: dict[str, Any] | None = None,
        max_retries: int | None = None,
        run_in_worktree: bool | None = None,
        missed_run_policy: str | None = None,
        missed_grace_seconds: int | None = None,
        max_catch_up_runs: int | None = None,
        archive_on_success: bool | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        current = _utc(now or self._now())
        with self._lock, self._connection:
            row = self._automation_row(automation_id)
            if row["pending_execution_id"] and row["next_run_at"] is None:
                raise AutomationBusyError("Running automation cannot be edited")
            updates: dict[str, Any] = {}
            if name is not None:
                normalized = name.strip()
                if not normalized or len(normalized) > 120:
                    raise AutomationValidationError(
                        "Automation name must contain 1 to 120 characters"
                    )
                updates["name"] = normalized
            if prompt is not None:
                normalized = prompt.strip()
                if not normalized or len(normalized) > 20_000:
                    raise AutomationValidationError(
                        "Automation prompt must contain 1 to 20000 characters"
                    )
                updates["prompt"] = normalized
            next_schedule = schedule or json.loads(row["schedule_json"])
            next_timezone = timezone or row["timezone"]
            if schedule is not None or timezone is not None:
                occurrence = next_occurrence(next_schedule, next_timezone, after=current)
                if occurrence is None:
                    raise AutomationValidationError("Schedule must have a future occurrence")
                updates.update(
                    {
                        "schedule_json": self._json(next_schedule),
                        "timezone": next_timezone,
                        "next_run_at": self._iso(occurrence),
                        "deferred_next_run_at": None,
                        "retry_count": 0,
                        "catch_up_batch_id": None,
                        "catch_up_remaining": 0,
                        "catch_up_future_at": None,
                    }
                )
            if project_context is not None:
                updates["project_context_json"] = self._json(project_context)
            if max_retries is not None:
                if max_retries < 0 or max_retries > 5:
                    raise AutomationValidationError(
                        "Automation max retries must be between 0 and 5"
                    )
                updates["max_retries"] = max_retries
            if run_in_worktree is not None:
                updates["run_in_worktree"] = int(run_in_worktree)
            if archive_on_success is not None:
                updates["archive_on_success"] = int(archive_on_success)
            if any(
                value is not None
                for value in (
                    missed_run_policy, missed_grace_seconds, max_catch_up_runs
                )
            ):
                policy, grace, catch_up_limit = _missed_policy(
                    missed_run_policy or str(row["missed_run_policy"]),
                    (
                        missed_grace_seconds
                        if missed_grace_seconds is not None
                        else int(row["missed_grace_seconds"])
                    ),
                    (
                        max_catch_up_runs
                        if max_catch_up_runs is not None
                        else int(row["max_catch_up_runs"])
                    ),
                )
                updates.update(
                    {
                        "missed_run_policy": policy,
                        "missed_grace_seconds": grace,
                        "max_catch_up_runs": catch_up_limit,
                        "catch_up_batch_id": None,
                        "catch_up_remaining": 0,
                        "catch_up_future_at": None,
                    }
                )
            if not updates:
                raise AutomationValidationError("At least one automation field is required")
            updates["updated_at"] = self._iso(current)
            assignments = ", ".join(f"{field} = ?" for field in updates)
            self._connection.execute(
                f"UPDATE automations SET {assignments} WHERE automation_id = ?",
                (*updates.values(), automation_id),
            )
            return self._automation(self._automation_row(automation_id))

    def set_enabled(self, automation_id: str, enabled: bool) -> dict[str, Any]:
        with self._lock, self._connection:
            row = self._automation_row(automation_id)
            current = self._now()
            if enabled:
                schedule = json.loads(row["schedule_json"])
                next_run = next_occurrence(schedule, row["timezone"], after=current)
                status = "active" if next_run is not None else "completed"
            else:
                next_run = (
                    datetime.fromisoformat(row["next_run_at"])
                    if row["next_run_at"]
                    else None
                )
                status = "paused"
            self._connection.execute(
                "UPDATE automations SET status = ?, next_run_at = ?, "
                "deferred_next_run_at = NULL, catch_up_batch_id = NULL, "
                "catch_up_remaining = 0, catch_up_future_at = NULL, updated_at = ? "
                "WHERE automation_id = ?",
                (
                    status,
                    self._iso(next_run) if next_run is not None else row["next_run_at"],
                    self._iso(current), automation_id,
                ),
            )
            return self._automation(self._automation_row(automation_id))

    def delete(self, automation_id: str) -> bool:
        with self._lock, self._connection:
            row = self._connection.execute(
                "SELECT pending_execution_id, next_run_at FROM automations "
                "WHERE automation_id = ?",
                (automation_id,),
            ).fetchone()
            if row is not None and row["pending_execution_id"] and row["next_run_at"] is None:
                raise AutomationBusyError("Running automation cannot be deleted")
            cursor = self._connection.execute(
                "DELETE FROM automations WHERE automation_id = ?", (automation_id,)
            )
            return cursor.rowcount > 0

    def trigger_now(
        self,
        automation_id: str,
        *,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        current = _utc(now or self._now())
        with self._lock, self._connection:
            row = self._automation_row(automation_id)
            if row["next_run_at"] is None and row["pending_execution_id"]:
                raise AutomationValidationError("Automation already has a running attempt")
            if int(row["catch_up_remaining"]):
                raise AutomationValidationError(
                    "Automation is already processing a missed-run catch-up batch"
                )
            self._connection.execute(
                """
                UPDATE automations SET status = 'active', next_run_at = ?,
                    pending_trigger_kind = 'manual',
                    deferred_next_run_at = CASE
                        WHEN next_run_at IS NULL THEN deferred_next_run_at
                        ELSE next_run_at
                    END,
                    updated_at = ? WHERE automation_id = ?
                """,
                (self._iso(current), self._iso(current), automation_id),
            )
            return self._automation(self._automation_row(automation_id))

    def claim_due(
        self,
        *,
        now: datetime | None = None,
        limit: int = 8,
        automation_id: str | None = None,
        catch_up_only: bool = False,
    ) -> list[dict[str, Any]]:
        current = _utc(now or self._now())
        claimed: list[dict[str, Any]] = []
        with self._lock, self._connection:
            filters = ""
            arguments: list[Any] = [self._iso(current)]
            if automation_id is not None:
                filters += " AND automation_id = ?"
                arguments.append(automation_id)
            if catch_up_only:
                filters += " AND catch_up_batch_id IS NOT NULL AND catch_up_remaining > 0"
            arguments.append(max(1, min(limit, 100)))
            rows = self._connection.execute(
                f"""
                SELECT * FROM automations
                WHERE status = 'active' AND next_run_at IS NOT NULL AND next_run_at <= ?
                {filters}
                ORDER BY next_run_at LIMIT ?
                """,
                arguments,
            ).fetchall()
            for row in rows:
                scheduled_for = datetime.fromisoformat(row["next_run_at"])
                schedule = json.loads(row["schedule_json"])
                policy, grace_seconds, catch_up_limit = _missed_policy(
                    str(row["missed_run_policy"]),
                    int(row["missed_grace_seconds"]),
                    int(row["max_catch_up_runs"]),
                )
                run_id = f"automation_run_{uuid4().hex}"
                execution_id = row["pending_execution_id"] or f"automation_execution_{uuid4().hex}"
                trigger_kind = str(row["pending_trigger_kind"] or "scheduled")
                attempt = int(row["retry_count"]) + 1
                missed_policy: str | None = None
                missed_count = 0
                missed_from: str | None = None
                missed_to: str | None = None
                missed_batch_id: str | None = None
                catch_up_batch_id = row["catch_up_batch_id"]
                catch_up_remaining = int(row["catch_up_remaining"])
                catch_up_future_at = row["catch_up_future_at"]

                if row["pending_execution_id"]:
                    deferred = row["deferred_next_run_at"]
                elif catch_up_batch_id and catch_up_remaining > 0:
                    missed_policy = "catch_up"
                    missed_batch_id = str(catch_up_batch_id)
                    following = next_occurrence(
                        schedule, row["timezone"], after=scheduled_for
                    )
                    catch_up_remaining -= 1
                    if catch_up_remaining > 0:
                        if following is None:
                            raise AutomationValidationError(
                                "Catch-up state has no remaining schedule occurrence"
                            )
                        deferred = self._iso(following)
                    else:
                        deferred = catch_up_future_at
                        catch_up_batch_id = None
                        catch_up_future_at = None
                else:
                    due, future = _due_occurrences(
                        schedule, row["timezone"], first=scheduled_for,
                        through=current,
                    )
                    missed = (
                        len(due) > 1
                        or current - due[0] > timedelta(seconds=grace_seconds)
                    )
                    if not missed:
                        deferred = row["deferred_next_run_at"] or (
                            self._iso(future) if future is not None else None
                        )
                    else:
                        missed_policy = policy
                        missed_from = self._iso(due[0])
                        missed_to = self._iso(due[-1])
                        missed_batch_id = f"automation_missed_{uuid4().hex}"
                        if policy == "skip":
                            self._connection.execute(
                                """
                                INSERT INTO automation_runs (
                                    run_id, execution_id, automation_id, thread_id,
                                    scheduled_for, attempt, status, started_at, finished_at,
                                    output_summary, missed_policy, missed_count,
                                    missed_from, missed_to, missed_batch_id
                                ) VALUES (?, ?, ?, ?, ?, 0, 'skipped', ?, ?, ?, ?, ?, ?, ?, ?)
                                """,
                                (
                                    run_id, execution_id, row["automation_id"],
                                    row["thread_id"], self._iso(due[-1]),
                                    self._iso(current), self._iso(current),
                                    f"Skipped {len(due)} missed schedule occurrences",
                                    policy, len(due), missed_from, missed_to,
                                    missed_batch_id,
                                ),
                            )
                            next_status = "active" if future is not None else "completed"
                            self._connection.execute(
                                """
                                UPDATE automations SET status = ?, next_run_at = ?,
                                    deferred_next_run_at = NULL,
                                    pending_execution_id = NULL, retry_count = 0,
                                    catch_up_batch_id = NULL, catch_up_remaining = 0,
                                    catch_up_future_at = NULL, last_run_at = ?, updated_at = ?
                                WHERE automation_id = ?
                                """,
                                (
                                    next_status,
                                    self._iso(future) if future is not None else None,
                                    self._iso(current), self._iso(current),
                                    row["automation_id"],
                                ),
                            )
                            continue
                        if policy == "coalesce":
                            scheduled_for = due[-1]
                            missed_count = len(due) - 1
                            deferred = self._iso(future) if future is not None else None
                        else:
                            selected = min(len(due), catch_up_limit)
                            scheduled_for = due[0]
                            missed_count = len(due) - selected
                            catch_up_remaining = selected - 1
                            if catch_up_remaining:
                                catch_up_batch_id = missed_batch_id
                                catch_up_future_at = (
                                    self._iso(future) if future is not None else None
                                )
                                deferred = self._iso(due[1])
                            else:
                                catch_up_batch_id = None
                                catch_up_future_at = None
                                deferred = self._iso(future) if future is not None else None
                self._connection.execute(
                    """
                    INSERT INTO automation_runs (
                        run_id, execution_id, automation_id, thread_id, scheduled_for,
                        attempt, status, started_at, missed_policy, missed_count,
                        missed_from, missed_to, missed_batch_id
                        , trigger_kind
                    ) VALUES (?, ?, ?, ?, ?, ?, 'running', ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        run_id, execution_id, row["automation_id"], row["thread_id"],
                        self._iso(scheduled_for), attempt, self._iso(current),
                        missed_policy, missed_count, missed_from, missed_to,
                        missed_batch_id, trigger_kind,
                    ),
                )
                self._connection.execute(
                    """
                    UPDATE automations SET next_run_at = NULL, pending_execution_id = ?,
                        deferred_next_run_at = ?, catch_up_batch_id = ?,
                        catch_up_remaining = ?, catch_up_future_at = ?,
                        last_run_at = ?, updated_at = ?
                    WHERE automation_id = ?
                    """,
                    (
                        execution_id, deferred, catch_up_batch_id,
                        catch_up_remaining, catch_up_future_at, self._iso(current),
                        self._iso(current), row["automation_id"],
                    ),
                )
                claimed.append(
                    {
                        "run_id": run_id,
                        "execution_id": execution_id,
                        "attempt": attempt,
                        "scheduled_for": self._iso(scheduled_for),
                        "trigger_kind": trigger_kind,
                        "automation": self._automation(row),
                    }
                )
        return claimed

    def finish_run(
        self,
        run_id: str,
        *,
        success: bool,
        output_summary: str = "",
        error: str = "",
        now: datetime | None = None,
    ) -> dict[str, Any]:
        current = _utc(now or self._now())
        with self._lock, self._connection:
            run = self._connection.execute(
                "SELECT * FROM automation_runs WHERE run_id = ?", (run_id,)
            ).fetchone()
            if run is None:
                raise KeyError(run_id)
            if run["status"] != "running":
                raise AutomationValidationError("Automation run is already terminal")
            automation = self._automation_row(run["automation_id"])
            deferred = automation["deferred_next_run_at"]
            retry_count = int(automation["retry_count"])
            will_retry = not success and retry_count < int(automation["max_retries"])
            if will_retry:
                next_run = current + timedelta(seconds=self.retry_delay_seconds)
                next_status = automation["status"]
                next_retry_count = retry_count + 1
            else:
                next_run = datetime.fromisoformat(deferred) if deferred else None
                next_status = automation["status"]
                if next_status != "paused":
                    next_status = "active" if next_run is not None else "completed"
                next_retry_count = 0
            terminal_status = "succeeded" if success else "failed"
            archive_requested = bool(
                success
                and run["trigger_kind"] == "scheduled"
                and automation["archive_on_success"]
                and next_status == "completed"
            )
            self._connection.execute(
                """
                UPDATE automation_runs SET status = ?, finished_at = ?,
                    output_summary = ?, error = ?, archive_status = ? WHERE run_id = ?
                """,
                (
                    terminal_status, self._iso(current), output_summary[:2_000],
                    error[:2_000], "pending" if archive_requested else "not_requested",
                    run_id,
                ),
            )
            self._connection.execute(
                """
                UPDATE automations SET status = ?, next_run_at = ?,
                    deferred_next_run_at = ?, retry_count = ?, updated_at = ?
                    , pending_execution_id = ?, pending_trigger_kind = ?
                WHERE automation_id = ?
                """,
                (
                    next_status,
                    self._iso(next_run) if next_run is not None else None,
                    deferred if will_retry else None,
                    next_retry_count,
                    self._iso(current),
                    automation["pending_execution_id"] if will_retry else None,
                    run["trigger_kind"] if will_retry else "scheduled",
                    automation["automation_id"],
                ),
            )
            if success or not will_retry:
                self._notify(
                    automation,
                    run_id,
                    success,
                    output_summary or error or terminal_status,
                    current,
                )
            return {
                "run": self.run(run_id),
                "automation": self._automation(self._automation_row(automation["automation_id"])),
                "will_retry": will_retry,
                "archive_requested": archive_requested,
            }

    def claim_pending_archives(self, *, limit: int = 50) -> list[dict[str, Any]]:
        """Claim durable post-success Session archive work, including crash recovery."""
        with self._lock, self._connection:
            rows = self._connection.execute(
                "SELECT * FROM automation_runs WHERE archive_status = 'pending' "
                "ORDER BY finished_at, rowid LIMIT ?",
                (max(1, min(limit, 200)),),
            ).fetchall()
            if rows:
                self._connection.executemany(
                    "UPDATE automation_runs SET archive_status = 'processing', "
                    "archive_error = NULL WHERE run_id = ?",
                    [(row["run_id"],) for row in rows],
                )
        return [dict(row) for row in rows]

    def finish_archive(
        self, run_id: str, *, success: bool, error: str = ""
    ) -> dict[str, Any]:
        with self._lock, self._connection:
            row = self._connection.execute(
                "SELECT archive_status FROM automation_runs WHERE run_id = ?", (run_id,)
            ).fetchone()
            if row is None:
                raise KeyError(run_id)
            if row["archive_status"] not in {"processing", "pending"}:
                raise AutomationValidationError("Automation archive receipt is terminal")
            self._connection.execute(
                "UPDATE automation_runs SET archive_status = ?, archive_error = ? "
                "WHERE run_id = ?",
                ("succeeded" if success else "failed", error[:2_000], run_id),
            )
            return self.run(run_id)

    def defer_archive(self, run_id: str, *, error: str = "") -> dict[str, Any]:
        with self._lock, self._connection:
            self._connection.execute(
                "UPDATE automation_runs SET archive_status = 'pending', archive_error = ? "
                "WHERE run_id = ? AND archive_status = 'processing'",
                (error[:2_000], run_id),
            )
            return self.run(run_id)

    def defer_run(
        self,
        run_id: str,
        *,
        delay_seconds: float,
        reason: str,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        """Release a claimed run without consuming retry budget or notifying failure."""
        current = _utc(now or self._now())
        next_run = current + timedelta(seconds=max(0.1, delay_seconds))
        with self._lock, self._connection:
            run = self._connection.execute(
                "SELECT * FROM automation_runs WHERE run_id = ?", (run_id,)
            ).fetchone()
            if run is None:
                raise KeyError(run_id)
            if run["status"] != "running":
                raise AutomationValidationError("Automation run is already terminal")
            automation = self._automation_row(run["automation_id"])
            self._connection.execute(
                "UPDATE automation_runs SET status = 'deferred', finished_at = ?, "
                "error = ? WHERE run_id = ?",
                (self._iso(current), reason[:2_000], run_id),
            )
            self._connection.execute(
                "UPDATE automations SET next_run_at = ?, updated_at = ? "
                "WHERE automation_id = ?",
                (
                    self._iso(next_run),
                    self._iso(current),
                    automation["automation_id"],
                ),
            )
            return {
                "run": self.run(run_id),
                "automation": self._automation(
                    self._automation_row(automation["automation_id"])
                ),
            }

    def cancel_run(
        self,
        run_id: str,
        *,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        """Record an explicit user cancellation without retrying or notifying failure."""
        current = _utc(now or self._now())
        with self._lock, self._connection:
            run = self._connection.execute(
                "SELECT * FROM automation_runs WHERE run_id = ?", (run_id,)
            ).fetchone()
            if run is None:
                raise KeyError(run_id)
            if run["status"] != "running":
                raise AutomationValidationError("Automation run is already terminal")
            automation = self._automation_row(run["automation_id"])
            deferred = automation["deferred_next_run_at"]
            next_run = datetime.fromisoformat(deferred) if deferred else None
            next_status = automation["status"]
            if next_status != "paused":
                next_status = "active" if next_run is not None else "completed"
            self._connection.execute(
                "UPDATE automation_runs SET status = 'cancelled', finished_at = ?, "
                "error = 'cancelled_by_user' WHERE run_id = ?",
                (self._iso(current), run_id),
            )
            self._connection.execute(
                "UPDATE automations SET status = ?, next_run_at = ?, "
                "deferred_next_run_at = NULL, retry_count = 0, "
                "pending_execution_id = NULL, updated_at = ? "
                "WHERE automation_id = ?",
                (
                    next_status,
                    self._iso(next_run) if next_run is not None else None,
                    self._iso(current),
                    automation["automation_id"],
                ),
            )
            return {
                "run": self.run(run_id),
                "automation": self._automation(
                    self._automation_row(automation["automation_id"])
                ),
            }

    def recover_interrupted(self, *, now: datetime | None = None) -> int:
        current = _utc(now or self._now())
        with self._lock, self._connection:
            self._connection.execute(
                "UPDATE automation_runs SET archive_status = 'pending' "
                "WHERE archive_status = 'processing'"
            )
            rows = self._connection.execute(
                "SELECT run_id FROM automation_runs WHERE status = 'running'"
            ).fetchall()
        for row in rows:
            self.finish_run(
                row["run_id"], success=False,
                error="Runtime restarted before the scheduled run completed", now=current,
            )
        return len(rows)

    def runs(self, automation_id: str, *, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._connection.execute(
                "SELECT * FROM automation_runs WHERE automation_id = ? "
                "ORDER BY started_at DESC, rowid DESC LIMIT ?",
                (automation_id, max(1, min(limit, 200))),
            ).fetchall()
        return [dict(row) for row in rows]

    def for_thread(self, thread_id: str) -> list[dict[str, Any]]:
        """Return definitions that must be removed or retargeted before task deletion."""
        with self._lock:
            rows = self._connection.execute(
                "SELECT * FROM automations WHERE thread_id = ? ORDER BY created_at",
                (thread_id,),
            ).fetchall()
        return [self._automation(row) for row in rows]

    def run(self, run_id: str) -> dict[str, Any]:
        row = self._connection.execute(
            "SELECT * FROM automation_runs WHERE run_id = ?", (run_id,)
        ).fetchone()
        if row is None:
            raise KeyError(run_id)
        return dict(row)

    def notifications(self, *, unread_only: bool = False, limit: int = 100) -> list[dict[str, Any]]:
        with self._lock:
            condition = "WHERE read = 0" if unread_only else ""
            rows = self._connection.execute(
                f"SELECT * FROM notifications {condition} ORDER BY created_at DESC LIMIT ?",
                (max(1, min(limit, 500)),),
            ).fetchall()
        return [{**dict(row), "read": bool(row["read"])} for row in rows]

    def mark_notification_read(self, notification_id: str) -> bool:
        with self._lock, self._connection:
            cursor = self._connection.execute(
                "UPDATE notifications SET read = 1 WHERE notification_id = ?",
                (notification_id,),
            )
            return cursor.rowcount > 0

    def close(self) -> None:
        with self._lock:
            self._connection.close()

    def _notify(
        self,
        automation: sqlite3.Row,
        run_id: str,
        success: bool,
        body: str,
        now: datetime,
    ) -> None:
        self._connection.execute(
            """
            INSERT INTO notifications (
                notification_id, automation_id, run_id, title,
                body, level, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                f"notification_{uuid4().hex}", automation["automation_id"], run_id,
                f"{automation['name']} · {'完成' if success else '失败'}",
                body[:2_000], "success" if success else "error", self._iso(now),
            ),
        )

    def _automation_row(self, automation_id: str) -> sqlite3.Row:
        row = self._connection.execute(
            "SELECT * FROM automations WHERE automation_id = ?", (automation_id,)
        ).fetchone()
        if row is None:
            raise KeyError(automation_id)
        return row

    @staticmethod
    def _automation(row: sqlite3.Row) -> dict[str, Any]:
        value = dict(row)
        policy, grace, catch_up_limit = _missed_policy(
            str(value.get("missed_run_policy") or ""),
            int(value.get("missed_grace_seconds", -1)),
            int(value.get("max_catch_up_runs", 0)),
        )
        remaining = int(value.get("catch_up_remaining", 0))
        batch_id = value.get("catch_up_batch_id")
        future_at = value.get("catch_up_future_at")
        if not 0 <= remaining < catch_up_limit:
            raise AutomationValidationError("Persisted catch-up count is invalid")
        if remaining and (
            not isinstance(batch_id, str)
            or not batch_id.startswith("automation_missed_")
            or len(batch_id) != 50
        ):
            raise AutomationValidationError("Persisted catch-up batch is invalid")
        if future_at is not None:
            try:
                datetime.fromisoformat(str(future_at))
            except ValueError as exc:
                raise AutomationValidationError(
                    "Persisted catch-up future boundary is invalid"
                ) from exc
        value["project_context"] = json.loads(value.pop("project_context_json"))
        value["schedule"] = json.loads(value.pop("schedule_json"))
        value["run_in_worktree"] = bool(value["run_in_worktree"])
        value["archive_on_success"] = bool(value["archive_on_success"])
        value["missed_run_policy"] = policy
        value["missed_grace_seconds"] = grace
        value["max_catch_up_runs"] = catch_up_limit
        return value


class AutomationScheduler:
    """Lifecycle-owned polling loop that executes atomically claimed work."""

    def __init__(
        self,
        store: AutomationStore,
        execute: Callable[[dict[str, Any], str], Awaitable[dict[str, Any]]],
        *,
        archive: Callable[[dict[str, Any]], Awaitable[bool]] | None = None,
        schedule_changed: Callable[[datetime | None], Any] | None = None,
        poll_seconds: float = 15.0,
    ) -> None:
        self.store = store
        self.execute = execute
        self.archive = archive
        self.schedule_changed = schedule_changed
        self.poll_seconds = max(0.1, poll_seconds)
        self._task: asyncio.Task[None] | None = None
        self._stopping = asyncio.Event()

    def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self.store.recover_interrupted()
        self._stopping.clear()
        self._task = asyncio.create_task(self._loop(), name="bigbox-automation-scheduler")

    async def stop(self) -> None:
        self._stopping.set()
        task = self._task
        self._task = None
        if task is None:
            return
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    async def run_due(
        self, *, now: datetime | None = None, automation_id: str | None = None
    ) -> int:
        try:
            claimed = await asyncio.to_thread(
                self.store.claim_due, now=now, automation_id=automation_id
            )
            tasks = [
                asyncio.create_task(
                    self._run_one(item),
                    name=f"bigbox-automation-{item['execution_id']}",
                )
                for item in claimed
            ]
            if tasks:
                await asyncio.gather(*tasks)
            await self._drain_archives()
            total = len(claimed)
            for item in claimed:
                while total < 100:
                    follow_up = await asyncio.to_thread(
                        self.store.claim_due,
                        now=now,
                        limit=1,
                        automation_id=item["automation"]["automation_id"],
                        catch_up_only=True,
                    )
                    if not follow_up:
                        break
                    await self._run_one(follow_up[0])
                    total += 1
            return total
        finally:
            if self.schedule_changed is not None:
                try:
                    await asyncio.to_thread(
                        self.schedule_changed,
                        self.store.next_wake_at(),
                    )
                except Exception:
                    logger.warning("Automation OS wake refresh failed", exc_info=True)

    async def _drain_archives(self) -> None:
        if self.archive is None:
            return
        receipts = await asyncio.to_thread(self.store.claim_pending_archives)
        for receipt in receipts:
            try:
                archived = await self.archive(receipt)
            except AutomationThreadBusy as exc:
                await asyncio.to_thread(
                    self.store.defer_archive, receipt["run_id"], error=str(exc)
                )
            except Exception as exc:  # noqa: BLE001 - durable post-run receipt
                await asyncio.to_thread(
                    self.store.finish_archive,
                    receipt["run_id"],
                    success=False,
                    error=f"{type(exc).__name__}: {exc}",
                )
            else:
                await asyncio.to_thread(
                    self.store.finish_archive,
                    receipt["run_id"],
                    success=archived,
                    error="" if archived else "Session not found",
                )

    async def _run_one(self, item: dict[str, Any]) -> None:
        try:
            result = await self.execute(item["automation"], item["execution_id"])
        except asyncio.CancelledError:
            if self._stopping.is_set():
                raise
            await asyncio.to_thread(self.store.cancel_run, item["run_id"])
        except AutomationThreadBusy as exc:
            await asyncio.to_thread(
                self.store.defer_run,
                item["run_id"],
                delay_seconds=5.0,
                reason=str(exc) or "thread_busy",
            )
        except Exception as exc:  # noqa: BLE001 - durable failure boundary
            await asyncio.to_thread(
                self.store.finish_run,
                item["run_id"],
                success=False,
                error=f"{type(exc).__name__}: {exc}"[:2_000],
            )
        else:
            output = result.get("output") if isinstance(result, dict) else result
            if isinstance(output, dict):
                summary = str(output.get("result") or output.get("status") or "完成")
            else:
                summary = str(output or "完成")
            await asyncio.to_thread(
                self.store.finish_run,
                item["run_id"],
                success=True,
                output_summary=summary[:2_000],
            )

    async def _loop(self) -> None:
        while not self._stopping.is_set():
            await self.run_due()
            try:
                await asyncio.wait_for(self._stopping.wait(), timeout=self.poll_seconds)
            except TimeoutError:
                continue

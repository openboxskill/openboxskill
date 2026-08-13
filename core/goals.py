"""Durable long-running goal state with append-only transition audit."""

from __future__ import annotations

import json
import logging
import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import RLock
from typing import Any, Literal
from uuid import uuid4

from core.safety.trust import redact_data

logger = logging.getLogger(__name__)

GoalStatus = Literal["active", "paused", "complete", "blocked", "cleared"]
UNFINISHED_GOAL_STATUSES = ("active", "paused", "blocked")
GOAL_PAUSE_CONDITIONS = ("on_blocked", "on_error")
_NON_DEFERRABLE_REASONS = frozenset({"thread_busy", "worker_stopped"})
_UNSET: Any = object()


def _parse_hhmm(value: Any, *, field: str) -> tuple[int, int]:
    text = str(value or "").strip()
    try:
        hour_text, minute_text = text.split(":", 1)
        hour, minute = int(hour_text), int(minute_text)
    except (ValueError, AttributeError) as exc:
        raise ValueError(f"Goal quiet hours {field} must use HH:MM") from exc
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError(f"Goal quiet hours {field} must use HH:MM")
    return hour, minute


class GoalTransitionError(ValueError):
    """Raised when a requested goal transition violates lifecycle rules."""


class GoalStore:
    """Persist one unfinished goal per task plus immutable lifecycle events."""

    def __init__(
        self,
        path: str | Path,
        *,
        blocked_threshold: int = 3,
        default_interval_seconds: float = 1.0,
    ) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.blocked_threshold = max(3, blocked_threshold)
        self.default_interval_seconds = max(0.1, float(default_interval_seconds))
        self._lock = RLock()
        self._schedule_observer: Callable[[], None] | None = None
        self._connection = sqlite3.connect(self.path, check_same_thread=False)
        self._connection.row_factory = sqlite3.Row
        self._initialize()

    def _initialize(self) -> None:
        with self._connection:
            self._connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS goals (
                    goal_id TEXT PRIMARY KEY,
                    thread_id TEXT NOT NULL,
                    objective TEXT NOT NULL,
                    success_criteria_json TEXT NOT NULL,
                    constraints_json TEXT NOT NULL,
                    status TEXT NOT NULL,
                    revision INTEGER NOT NULL DEFAULT 1,
                    block_streak INTEGER NOT NULL DEFAULT 0,
                    block_epoch INTEGER NOT NULL DEFAULT 0,
                    last_block_reason TEXT,
                    terminal_reason TEXT,
                    evidence_json TEXT NOT NULL DEFAULT '[]',
                    last_run_id TEXT,
                    last_run_status TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    completed_at TEXT,
                    cleared_at TEXT,
                    auto_continue INTEGER NOT NULL DEFAULT 1,
                    continuation_status TEXT NOT NULL DEFAULT 'queued',
                    next_continue_at TEXT,
                    lease_until TEXT,
                    continuation_run_id TEXT,
                    continuation_round INTEGER NOT NULL DEFAULT 0,
                    no_progress_streak INTEGER NOT NULL DEFAULT 0,
                    last_progress_sha256 TEXT,
                    last_audit_json TEXT NOT NULL DEFAULT '{}',
                    handoff_transfer_id TEXT,
                    handoff_source_host_id TEXT,
                    handoff_source_goal_id TEXT,
                    handoff_source_revision TEXT,
                    handoff_source_status TEXT,
                    handoff_imported_at TEXT,
                    project_move_id TEXT,
                    project_move_source_project_id TEXT,
                    project_move_target_project_id TEXT,
                    project_moved_at TEXT
                );
                CREATE UNIQUE INDEX IF NOT EXISTS ux_goals_unfinished_thread
                ON goals(thread_id)
                WHERE status IN ('active', 'paused', 'blocked');
                CREATE INDEX IF NOT EXISTS ix_goals_thread_updated
                ON goals(thread_id, updated_at DESC);
                CREATE TABLE IF NOT EXISTS goal_events (
                    event_id TEXT PRIMARY KEY,
                    goal_id TEXT NOT NULL,
                    thread_id TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    from_status TEXT,
                    to_status TEXT,
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS ix_goal_events_goal_created
                ON goal_events(goal_id, created_at ASC);
                CREATE TABLE IF NOT EXISTS goal_handoff_exports (
                    transfer_id TEXT PRIMARY KEY,
                    goal_id TEXT NOT NULL,
                    thread_id TEXT NOT NULL,
                    source_goal_revision INTEGER NOT NULL,
                    post_goal_revision INTEGER NOT NULL,
                    session_source_revision TEXT NOT NULL,
                    bundle_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS ix_goal_handoff_exports_retry
                ON goal_handoff_exports(thread_id, post_goal_revision,
                    session_source_revision, created_at DESC);
                """
            )
            columns = {
                str(row["name"])
                for row in self._connection.execute("PRAGMA table_info(goals)")
            }
            if "last_block_reason" not in columns:
                self._connection.execute(
                    "ALTER TABLE goals ADD COLUMN last_block_reason TEXT"
                )
            migrations = {
                "auto_continue": "INTEGER NOT NULL DEFAULT 1",
                "continuation_status": "TEXT NOT NULL DEFAULT 'queued'",
                "next_continue_at": "TEXT",
                "lease_until": "TEXT",
                "continuation_run_id": "TEXT",
                "continuation_round": "INTEGER NOT NULL DEFAULT 0",
                "no_progress_streak": "INTEGER NOT NULL DEFAULT 0",
                "last_progress_sha256": "TEXT",
                "last_audit_json": "TEXT NOT NULL DEFAULT '{}'",
                "handoff_transfer_id": "TEXT",
                "handoff_source_host_id": "TEXT",
                "handoff_source_goal_id": "TEXT",
                "handoff_source_revision": "TEXT",
                "handoff_source_status": "TEXT",
                "handoff_imported_at": "TEXT",
                "project_move_id": "TEXT",
                "project_move_source_project_id": "TEXT",
                "project_move_target_project_id": "TEXT",
                "project_moved_at": "TEXT",
                "continuation_interval_seconds": "REAL",
                "quiet_hours_json": "TEXT",
                "max_consecutive_rounds": "INTEGER",
                "max_daily_rounds": "INTEGER",
                "pause_conditions_json": "TEXT",
                "daily_round_count": "INTEGER NOT NULL DEFAULT 0",
                "daily_round_date": "TEXT",
            }
            for name, definition in migrations.items():
                if name not in columns:
                    self._connection.execute(
                        f"ALTER TABLE goals ADD COLUMN {name} {definition}"
                    )
            self._connection.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS ux_goals_handoff_transfer "
                "ON goals(handoff_transfer_id) WHERE handoff_transfer_id IS NOT NULL"
            )

    @staticmethod
    def _now() -> str:
        return datetime.now(UTC).isoformat()

    @staticmethod
    def _json(value: Any) -> str:
        return json.dumps(redact_data(value), ensure_ascii=False, separators=(",", ":"))

    @staticmethod
    def _normalize_text_list(values: list[str] | None, *, limit: int = 20) -> list[str]:
        normalized = []
        for value in values or []:
            text = str(value).strip()
            if text and text not in normalized:
                normalized.append(text[:2_000])
            if len(normalized) >= limit:
                break
        return normalized

    def set_schedule_observer(self, callback: Callable[[], None] | None) -> None:
        """Install a best-effort hook fired after continuation schedule changes."""
        self._schedule_observer = callback

    def _notify_schedule_changed(self) -> None:
        callback = self._schedule_observer
        if callback is None:
            return
        try:
            callback()
        except Exception:  # observers must never rewrite Goal state
            logger.warning("Goal schedule observer failed", exc_info=True)

    @staticmethod
    def _validate_quiet_hours(value: Any) -> dict[str, str] | None:
        if value is None:
            return None
        if not isinstance(value, dict):
            raise ValueError(  # noqa: TRY004 - routes map ValueError to 422
                "Goal quiet hours must be an object with start and end"
            )
        start_hour, start_minute = _parse_hhmm(value.get("start"), field="start")
        end_hour, end_minute = _parse_hhmm(value.get("end"), field="end")
        if (start_hour, start_minute) == (end_hour, end_minute):
            raise ValueError("Goal quiet hours start and end must differ")
        return {
            "start": f"{start_hour:02d}:{start_minute:02d}",
            "end": f"{end_hour:02d}:{end_minute:02d}",
        }

    @staticmethod
    def _validate_pause_conditions(value: Any) -> list[str] | None:
        if value is None:
            return None
        if not isinstance(value, list | tuple):
            raise ValueError(  # noqa: TRY004 - routes map ValueError to 422
                "Goal pause conditions must be a list"
            )
        conditions = []
        for item in value:
            condition = str(item).strip()
            if condition not in GOAL_PAUSE_CONDITIONS:
                raise ValueError(
                    f"Goal pause condition must be one of {list(GOAL_PAUSE_CONDITIONS)}"
                )
            if condition not in conditions:
                conditions.append(condition)
        return conditions

    @staticmethod
    def _validate_interval(value: Any) -> float | None:
        if value is None:
            return None
        interval = float(value)
        if not (1.0 <= interval <= 86_400.0):
            raise ValueError("Goal continuation interval must be 1 to 86400 seconds")
        return interval

    @staticmethod
    def _validate_round_limit(value: Any, *, field: str) -> int | None:
        if value is None:
            return None
        limit = int(value)
        if not (1 <= limit <= 100_000):
            raise ValueError(f"Goal {field} must be 1 to 100000")
        return limit

    @staticmethod
    def _apply_quiet_hours(when: datetime, quiet_hours: dict[str, str] | None) -> datetime:
        """Defer a due instant inside the quiet window to the window end.

        Quiet hours are evaluated in the system local timezone (documented
        behavior); the window may cross midnight. The result is UTC.
        """
        if not quiet_hours:
            return when
        start_hour, start_minute = _parse_hhmm(quiet_hours.get("start"), field="start")
        end_hour, end_minute = _parse_hhmm(quiet_hours.get("end"), field="end")
        local = when.astimezone()
        start_minutes = start_hour * 60 + start_minute
        end_minutes = end_hour * 60 + end_minute
        current_minutes = local.hour * 60 + local.minute
        if start_minutes < end_minutes:
            inside = start_minutes <= current_minutes < end_minutes
        else:
            inside = current_minutes >= start_minutes or current_minutes < end_minutes
        if not inside:
            return when
        window_end = local.replace(
            hour=end_hour, minute=end_minute, second=0, microsecond=0
        )
        if window_end <= local:
            window_end += timedelta(days=1)
        return window_end.astimezone(UTC)

    def _schedule_next_iso(
        self,
        *,
        now: datetime,
        delay_seconds: float,
        quiet_hours: dict[str, str] | None,
    ) -> str:
        candidate = now + timedelta(seconds=max(0.0, delay_seconds))
        candidate = self._apply_quiet_hours(candidate, quiet_hours)
        return candidate.isoformat()

    def _row_cadence(self, row: sqlite3.Row) -> tuple[float, dict[str, str] | None]:
        interval = row["continuation_interval_seconds"]
        delay = (
            float(interval)
            if interval is not None
            else self.default_interval_seconds
        )
        quiet_raw = row["quiet_hours_json"]
        quiet_hours = json.loads(quiet_raw) if quiet_raw else None
        return delay, quiet_hours

    @staticmethod
    def _row_pause_conditions(row: sqlite3.Row) -> list[str]:
        raw = row["pause_conditions_json"]
        return list(json.loads(raw)) if raw else []

    def create(
        self,
        thread_id: str,
        objective: str,
        *,
        success_criteria: list[str] | None = None,
        constraints: list[str] | None = None,
        auto_continue: bool = True,
        initial_delay_seconds: float = 5.0,
        continuation_interval_seconds: float | None = None,
        quiet_hours: dict[str, str] | None = None,
        max_consecutive_rounds: int | None = None,
        max_daily_rounds: int | None = None,
        pause_conditions: list[str] | None = None,
        actor: str = "user",
    ) -> dict[str, Any]:
        objective = objective.strip()
        if not objective or len(objective) > 20_000:
            raise ValueError("Goal objective must contain 1 to 20000 characters")
        interval = self._validate_interval(continuation_interval_seconds)
        quiet = self._validate_quiet_hours(quiet_hours)
        max_consecutive = self._validate_round_limit(
            max_consecutive_rounds, field="max_consecutive_rounds"
        )
        max_daily = self._validate_round_limit(
            max_daily_rounds, field="max_daily_rounds"
        )
        conditions = self._validate_pause_conditions(pause_conditions)
        now = self._now()
        goal_id = f"goal_{uuid4().hex}"
        criteria = self._normalize_text_list(success_criteria)
        if not criteria:
            criteria = [objective]
        bounds = self._normalize_text_list(constraints)
        first_delay = (
            interval if interval is not None else max(0, initial_delay_seconds)
        )
        first_continue_at = self._schedule_next_iso(
            now=datetime.now(UTC),
            delay_seconds=first_delay,
            quiet_hours=quiet,
        )
        with self._lock, self._connection:
            if self._current_row(thread_id, unfinished_only=True) is not None:
                raise GoalTransitionError("Thread already has an unfinished goal")
            self._connection.execute(
                """
                INSERT INTO goals (
                    goal_id, thread_id, objective, success_criteria_json,
                    constraints_json, status, auto_continue,
                    continuation_status, next_continue_at, created_at, updated_at,
                    continuation_interval_seconds, quiet_hours_json,
                    max_consecutive_rounds, max_daily_rounds, pause_conditions_json
                ) VALUES (?, ?, ?, ?, ?, 'active', ?, 'queued', ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    goal_id,
                    thread_id,
                    objective,
                    self._json(criteria),
                    self._json(bounds),
                    int(auto_continue),
                    first_continue_at,
                    now,
                    now,
                    interval,
                    self._json(quiet) if quiet else None,
                    max_consecutive,
                    max_daily,
                    self._json(conditions) if conditions else None,
                ),
            )
            self._event(
                goal_id,
                thread_id,
                "created",
                actor,
                None,
                "active",
                {
                    "success_criteria": criteria,
                    "constraints": bounds,
                    "auto_continue": bool(auto_continue),
                    "continuation_interval_seconds": interval,
                    "quiet_hours": quiet,
                    "max_consecutive_rounds": max_consecutive,
                    "max_daily_rounds": max_daily,
                    "pause_conditions": conditions,
                },
                now,
            )
            goal = self._row_to_goal(self._goal_row(goal_id))
        self._notify_schedule_changed()
        return goal

    def current(self, thread_id: str, *, include_terminal: bool = True) -> dict[str, Any] | None:
        with self._lock:
            row = self._current_row(thread_id, unfinished_only=not include_terminal)
            return None if row is None else self._row_to_goal(row)

    def unfinished(self, thread_id: str) -> dict[str, Any] | None:
        return self.current(thread_id, include_terminal=False)

    def pause(self, thread_id: str, *, actor: str = "user") -> dict[str, Any]:
        return self._transition(thread_id, "paused", actor=actor, allowed_from={"active"})

    def prepare_project_move(
        self,
        thread_id: str,
        *,
        move_id: str,
        source_project_id: str | None,
        target_project_id: str | None,
    ) -> tuple[dict[str, Any], bool]:
        """Pause and reset one Goal at an idempotent project semantic boundary."""
        with self._lock, self._connection:
            row = self._require_unfinished(thread_id)
            if row["project_move_id"] == move_id:
                if row["project_move_target_project_id"] != target_project_id:
                    raise GoalTransitionError(
                        "Goal project move ID targets a different project"
                    )
                return self._row_to_goal(row), False
            if row["continuation_status"] == "running" or row["continuation_run_id"]:
                raise GoalTransitionError("Running Goal continuation cannot change project")
            now = self._now()
            self._connection.execute(
                """
                UPDATE goals SET status = 'paused', revision = revision + 1,
                    block_streak = 0, block_epoch = block_epoch + 1,
                    last_block_reason = NULL, terminal_reason = NULL,
                    evidence_json = '[]', last_run_id = NULL, last_run_status = NULL,
                    continuation_status = 'paused', next_continue_at = NULL,
                    lease_until = NULL, continuation_run_id = NULL,
                    continuation_round = 0, no_progress_streak = 0,
                    last_progress_sha256 = NULL, last_audit_json = '{}',
                    project_move_id = ?, project_move_source_project_id = ?,
                    project_move_target_project_id = ?, project_moved_at = ?,
                    updated_at = ? WHERE goal_id = ?
                """,
                (
                    move_id,
                    source_project_id,
                    target_project_id,
                    now,
                    now,
                    row["goal_id"],
                ),
            )
            self._event(
                row["goal_id"],
                thread_id,
                "project_semantic_restart",
                "user",
                row["status"],
                "paused",
                {
                    "move_id": move_id,
                    "source_project_id": source_project_id,
                    "target_project_id": target_project_id,
                    "execution_boundary": "semantic_restart",
                },
                now,
            )
            moved = self._row_to_goal(self._goal_row(row["goal_id"]))
        self._notify_schedule_changed()
        return moved, True

    def fork(self, source_thread_id: str, destination_thread_id: str) -> dict[str, Any] | None:
        source = self.unfinished(source_thread_id)
        if source is None:
            return None
        forked = self.create(
            destination_thread_id,
            source["objective"],
            success_criteria=source["success_criteria"],
            constraints=source["constraints"],
            actor="runtime",
            auto_continue=bool(source.get("auto_continue", True)),
        )
        now = self._now()
        with self._lock, self._connection:
            self._event(
                forked["goal_id"], destination_thread_id, "forked", "runtime",
                None, "active", {"parent_goal_id": source["goal_id"]}, now,
            )
        return forked

    def latest_handoff_export(
        self,
        thread_id: str,
        *,
        goal_revision: int,
        session_source_revision: str,
    ) -> dict[str, Any] | None:
        """Return the exact prior prepared bundle while its source state is unchanged."""
        with self._lock:
            current = self._current_row(thread_id, unfinished_only=True)
            if current is None or int(current["revision"]) != int(goal_revision):
                return None
            row = self._connection.execute(
                "SELECT bundle_json FROM goal_handoff_exports "
                "WHERE thread_id = ? AND post_goal_revision = ? "
                "AND session_source_revision = ? ORDER BY created_at DESC LIMIT 1",
                (thread_id, int(goal_revision), session_source_revision),
            ).fetchone()
        return None if row is None else json.loads(row["bundle_json"])

    def prepare_handoff_export(
        self,
        thread_id: str,
        *,
        bundle: dict[str, Any],
        expected_goal_revision: int,
        session_source_revision: str,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Persist one export receipt and relinquish active continuation ownership."""
        now = self._now()
        transfer_id = str(bundle["transfer_id"])
        with self._lock, self._connection:
            duplicate = self._connection.execute(
                "SELECT thread_id, bundle_json FROM goal_handoff_exports WHERE transfer_id = ?",
                (transfer_id,),
            ).fetchone()
            if duplicate is not None:
                if duplicate["thread_id"] != thread_id:
                    raise GoalTransitionError("Goal handoff export identity conflicts")
                return self._row_to_goal(self._require_unfinished(thread_id)), json.loads(
                    duplicate["bundle_json"]
                )
            row = self._require_unfinished(thread_id)
            if int(row["revision"]) != int(expected_goal_revision):
                raise GoalTransitionError("Goal changed while preparing handoff")
            source_status = str(row["status"])
            target_status = "paused" if source_status == "active" else source_status
            post_revision = int(row["revision"]) + 1
            self._connection.execute(
                "UPDATE goals SET status = ?, revision = ?, continuation_status = ?, "
                "next_continue_at = NULL, lease_until = NULL, continuation_run_id = NULL, "
                "updated_at = ? WHERE goal_id = ?",
                (target_status, post_revision, target_status, now, row["goal_id"]),
            )
            self._connection.execute(
                "INSERT INTO goal_handoff_exports VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    transfer_id,
                    row["goal_id"],
                    thread_id,
                    int(row["revision"]),
                    post_revision,
                    session_source_revision,
                    json.dumps(bundle, ensure_ascii=False, separators=(",", ":")),
                    now,
                ),
            )
            self._connection.execute(
                "DELETE FROM goal_handoff_exports WHERE goal_id = ? AND transfer_id IN ("
                "SELECT transfer_id FROM goal_handoff_exports WHERE goal_id = ? "
                "ORDER BY created_at DESC LIMIT -1 OFFSET 20)",
                (row["goal_id"], row["goal_id"]),
            )
            self._event(
                row["goal_id"],
                thread_id,
                "handoff_exported",
                "user",
                source_status,
                target_status,
                {
                    "transfer_id": transfer_id,
                    "source_revision": bundle["source_revision"],
                    "session_source_revision": session_source_revision,
                },
                now,
            )
            exported = self._row_to_goal(self._goal_row(row["goal_id"]))
        self._notify_schedule_changed()
        return exported, bundle

    def import_handoff(
        self,
        thread_id: str,
        *,
        bundle: dict[str, Any],
    ) -> tuple[dict[str, Any], bool]:
        """Idempotently materialize one foreign Goal as locally paused work."""
        transfer_id = str(bundle["transfer_id"])
        source_revision = str(bundle["source_revision"])
        public = bundle["goal"]
        source_host_id = str(bundle["session_bundle"]["source_host_id"])
        now = self._now()
        with self._lock, self._connection:
            existing = self._connection.execute(
                "SELECT * FROM goals WHERE handoff_transfer_id = ?",
                (transfer_id,),
            ).fetchone()
            if existing is not None:
                if (
                    existing["thread_id"] != thread_id
                    or existing["handoff_source_revision"] != source_revision
                ):
                    raise GoalTransitionError("Goal handoff identity conflicts")
                return self._row_to_goal(existing), False
            if self._current_row(thread_id, unfinished_only=True) is not None:
                raise GoalTransitionError("Destination task already has an unfinished goal")
            goal_id = f"goal_{uuid4().hex}"
            self._connection.execute(
                """
                INSERT INTO goals (
                    goal_id, thread_id, objective, success_criteria_json,
                    constraints_json, status, revision, auto_continue,
                    continuation_status, next_continue_at, created_at, updated_at,
                    handoff_transfer_id, handoff_source_host_id,
                    handoff_source_goal_id, handoff_source_revision,
                    handoff_source_status, handoff_imported_at
                ) VALUES (?, ?, ?, ?, ?, 'paused', 1, ?, 'paused', NULL, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    goal_id,
                    thread_id,
                    public["objective"],
                    self._json(public["success_criteria"]),
                    self._json(public["constraints"]),
                    int(public["auto_continue"]),
                    now,
                    now,
                    transfer_id,
                    source_host_id,
                    public["source_goal_id"],
                    source_revision,
                    public["source_status"],
                    now,
                ),
            )
            self._event(
                goal_id,
                thread_id,
                "handoff_imported",
                "user",
                public["source_status"],
                "paused",
                {
                    "transfer_id": transfer_id,
                    "source_host_id": source_host_id,
                    "source_goal_id": public["source_goal_id"],
                    "source_revision": source_revision,
                    "execution_boundary": bundle["execution_boundary"],
                    "evidence_receipts": public["evidence_receipts"],
                },
                now,
            )
            imported = self._row_to_goal(self._goal_row(goal_id))
        self._notify_schedule_changed()
        return imported, True

    def resume(self, thread_id: str, *, actor: str = "user") -> dict[str, Any]:
        return self._transition(
            thread_id,
            "active",
            actor=actor,
            allowed_from={"paused", "blocked"},
            reset_block_streak=True,
            event_type="resumed",
        )

    def clear(self, thread_id: str, *, actor: str = "user") -> dict[str, Any]:
        return self._transition(
            thread_id,
            "cleared",
            actor=actor,
            allowed_from=set(UNFINISHED_GOAL_STATUSES),
            event_type="cleared",
        )

    def edit(
        self,
        thread_id: str,
        *,
        objective: str | None = None,
        success_criteria: list[str] | None = None,
        constraints: list[str] | None = None,
        actor: str = "user",
    ) -> dict[str, Any]:
        with self._lock, self._connection:
            row = self._require_unfinished(thread_id)
            updates: dict[str, Any] = {}
            if objective is not None:
                normalized = objective.strip()
                if not normalized or len(normalized) > 20_000:
                    raise ValueError("Goal objective must contain 1 to 20000 characters")
                updates["objective"] = normalized
            if success_criteria is not None:
                criteria = self._normalize_text_list(success_criteria)
                if not criteria:
                    raise ValueError("Goal success criteria cannot be empty")
                updates["success_criteria_json"] = self._json(criteria)
            if constraints is not None:
                updates["constraints_json"] = self._json(
                    self._normalize_text_list(constraints)
                )
            if not updates:
                raise ValueError("At least one goal field is required")
            now = self._now()
            assignments = ", ".join(f"{name} = ?" for name in updates)
            self._connection.execute(
                f"UPDATE goals SET {assignments}, revision = revision + 1, "
                "continuation_status = CASE WHEN status = 'active' THEN 'queued' "
                "ELSE continuation_status END, "
                "next_continue_at = CASE WHEN status = 'active' THEN ? "
                "ELSE next_continue_at END, lease_until = NULL, "
                "continuation_run_id = NULL, no_progress_streak = 0, "
                "last_progress_sha256 = NULL, updated_at = ? WHERE goal_id = ?",
                (*updates.values(), now, now, row["goal_id"]),
            )
            self._event(
                row["goal_id"], thread_id, "edited", actor,
                row["status"], row["status"], {"fields": sorted(updates)}, now,
            )
            goal = self._row_to_goal(self._goal_row(row["goal_id"]))
        self._notify_schedule_changed()
        return goal

    def set_cadence(
        self,
        thread_id: str,
        *,
        continuation_interval_seconds: Any = _UNSET,
        quiet_hours: Any = _UNSET,
        max_consecutive_rounds: Any = _UNSET,
        max_daily_rounds: Any = _UNSET,
        pause_conditions: Any = _UNSET,
        actor: str = "user",
    ) -> dict[str, Any]:
        """Update per-Goal continuation cadence without touching run evidence.

        A running round is never interrupted: while a claim is in flight only
        the configuration columns change and the new cadence applies from the
        next scheduled round.
        """
        with self._lock, self._connection:
            row = self._require_unfinished(thread_id)
            updates: dict[str, Any] = {}
            if continuation_interval_seconds is not _UNSET:
                updates["continuation_interval_seconds"] = self._validate_interval(
                    continuation_interval_seconds
                )
            if quiet_hours is not _UNSET:
                quiet = self._validate_quiet_hours(quiet_hours)
                updates["quiet_hours_json"] = self._json(quiet) if quiet else None
            if max_consecutive_rounds is not _UNSET:
                updates["max_consecutive_rounds"] = self._validate_round_limit(
                    max_consecutive_rounds, field="max_consecutive_rounds"
                )
            if max_daily_rounds is not _UNSET:
                updates["max_daily_rounds"] = self._validate_round_limit(
                    max_daily_rounds, field="max_daily_rounds"
                )
            if pause_conditions is not _UNSET:
                conditions = self._validate_pause_conditions(pause_conditions)
                updates["pause_conditions_json"] = (
                    self._json(conditions) if conditions else None
                )
            if not updates:
                raise ValueError("At least one cadence field is required")
            running = row["continuation_status"] == "running"
            reschedule = (
                row["status"] == "active"
                and not running
                and bool(row["auto_continue"])
            )
            now = self._now()
            assignments = ", ".join(f"{name} = ?" for name in updates)
            values: list[Any] = list(updates.values())
            schedule_sql = ""
            next_at: str | None = None
            if reschedule:
                merged = {**dict(row), **updates}
                quiet = (
                    json.loads(merged["quiet_hours_json"])
                    if merged["quiet_hours_json"]
                    else None
                )
                interval = merged["continuation_interval_seconds"]
                delay = (
                    float(interval)
                    if interval is not None
                    else self.default_interval_seconds
                )
                next_at = self._schedule_next_iso(
                    now=datetime.now(UTC),
                    delay_seconds=delay,
                    quiet_hours=quiet,
                )
                schedule_sql = ", next_continue_at = ?"
            params: list[Any] = [*values, now]
            if next_at is not None:
                params.append(next_at)
            params.append(row["goal_id"])
            self._connection.execute(
                f"UPDATE goals SET {assignments}, revision = revision + 1, "
                f"updated_at = ?{schedule_sql} WHERE goal_id = ?",
                params,
            )
            self._event(
                row["goal_id"],
                thread_id,
                "cadence_updated",
                actor,
                row["status"],
                row["status"],
                {
                    "fields": sorted(updates),
                    "applied": "next_round" if running else "immediate",
                },
                now,
            )
            goal = self._row_to_goal(self._goal_row(row["goal_id"]))
        self._notify_schedule_changed()
        return goal

    def next_continuation_at(self) -> datetime | None:
        """Return the earliest durable due continuation across active Goals."""
        with self._lock:
            row = self._connection.execute(
                "SELECT MIN(next_continue_at) AS next_at FROM goals "
                "WHERE status = 'active' AND auto_continue = 1 "
                "AND continuation_status IN ('queued', 'deferred') "
                "AND next_continue_at IS NOT NULL"
            ).fetchone()
        value = None if row is None else row["next_at"]
        return datetime.fromisoformat(value) if value else None

    def complete(
        self,
        thread_id: str,
        *,
        evidence: list[dict[str, Any]],
        actor: str = "agent",
        reason: str = "",
    ) -> dict[str, Any]:
        grounded = [dict(item) for item in evidence if isinstance(item, dict) and item]
        if not grounded:
            raise GoalTransitionError("Goal completion requires evidence")
        return self._transition(
            thread_id,
            "complete",
            actor=actor,
            allowed_from={"active"},
            event_type="completed",
            terminal_reason=reason.strip()[:2_000] or None,
            evidence=grounded[:50],
        )

    def observe_blocked(
        self,
        thread_id: str,
        *,
        reason: str,
        run_id: str,
        actor: str = "agent",
    ) -> dict[str, Any]:
        normalized_reason = reason.strip()
        if not normalized_reason:
            raise ValueError("Blocked reason is required")
        with self._lock, self._connection:
            row = self._require_unfinished(thread_id)
            if row["status"] != "active":
                raise GoalTransitionError("Only an active goal can observe a blocker")
            same_condition = str(row["last_block_reason"] or "") == normalized_reason
            streak = int(row["block_streak"]) + 1 if same_condition else 1
            blocked = streak >= self.blocked_threshold
            status = "blocked" if blocked else "active"
            now = self._now()
            self._connection.execute(
                """
                UPDATE goals SET block_streak = ?, last_block_reason = ?,
                    status = ?, terminal_reason = ?,
                    last_run_id = ?, last_run_status = 'blocked',
                    continuation_status = CASE WHEN ? THEN 'blocked'
                        ELSE continuation_status END,
                    next_continue_at = CASE WHEN ? THEN NULL ELSE next_continue_at END,
                    lease_until = CASE WHEN ? THEN NULL ELSE lease_until END,
                    continuation_run_id = CASE WHEN ? THEN NULL
                        ELSE continuation_run_id END,
                    updated_at = ?
                WHERE goal_id = ?
                """,
                (
                    streak,
                    normalized_reason,
                    status,
                    normalized_reason[:2_000] if blocked else None,
                    run_id,
                    blocked,
                    blocked,
                    blocked,
                    blocked,
                    now,
                    row["goal_id"],
                ),
            )
            self._event(
                row["goal_id"], thread_id,
                "blocked" if blocked else "block_observed", actor,
                "active", status,
                {"reason": normalized_reason[:2_000], "run_id": run_id, "streak": streak},
                now,
            )
            goal = self._row_to_goal(self._goal_row(row["goal_id"]))
        if blocked:
            self._notify_schedule_changed()
        return goal

    def record_run(
        self,
        thread_id: str,
        *,
        run_id: str,
        status: str,
        evidence: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any] | None:
        with self._lock, self._connection:
            row = self._current_row(thread_id, unfinished_only=True)
            if row is None:
                return None
            now = self._now()
            reset_blocker = status != "blocked"
            self._connection.execute(
                """
                UPDATE goals SET last_run_id = ?, last_run_status = ?,
                    block_streak = CASE WHEN ? THEN 0 ELSE block_streak END,
                    last_block_reason = CASE WHEN ? THEN NULL ELSE last_block_reason END,
                    updated_at = ?
                WHERE goal_id = ?
                """,
                (
                    run_id, status[:80], reset_blocker, reset_blocker,
                    now, row["goal_id"],
                ),
            )
            self._event(
                row["goal_id"], thread_id, "run_recorded", "runtime",
                row["status"], row["status"],
                {"run_id": run_id, "status": status[:80], "evidence": (evidence or [])[:20]},
                now,
            )
            return self._row_to_goal(self._goal_row(row["goal_id"]))

    def events(self, goal_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._connection.execute(
                "SELECT * FROM goal_events WHERE goal_id = ? ORDER BY created_at, rowid",
                (goal_id,),
            ).fetchall()
        return [
            {
                **dict(row),
                "payload": json.loads(row["payload_json"]),
            }
            for row in rows
        ]

    def recent_evidence(
        self,
        thread_id: str,
        *,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """Return bounded structured evidence from prior runs of the current goal."""
        goal = self.current(thread_id)
        if goal is None:
            return []
        result: list[dict[str, Any]] = []
        for event in self.events(goal["goal_id"]):
            if event["event_type"] != "run_recorded":
                continue
            for item in event["payload"].get("evidence") or []:
                if isinstance(item, dict) and item:
                    result.append(dict(item))
        return result[-max(1, min(limit, 500)) :]

    def recover_continuations(self) -> int:
        """Release leases left running by an earlier process."""
        now = self._now()
        with self._lock, self._connection:
            rows = self._connection.execute(
                "SELECT goal_id, thread_id, continuation_run_id FROM goals "
                "WHERE status = 'active' AND continuation_status = 'running'"
            ).fetchall()
            for row in rows:
                self._connection.execute(
                    """
                    UPDATE goals SET continuation_status = 'queued',
                        next_continue_at = ?, lease_until = NULL,
                        continuation_run_id = NULL, updated_at = ?
                    WHERE goal_id = ?
                    """,
                    (now, now, row["goal_id"]),
                )
                self._event(
                    row["goal_id"], row["thread_id"], "continuation_recovered",
                    "runtime", "active", "active",
                    {"run_id": row["continuation_run_id"]}, now,
                )
            return len(rows)

    def claim_due_continuations(
        self,
        *,
        now: datetime | None = None,
        lease_seconds: float = 300.0,
        limit: int = 4,
    ) -> list[dict[str, Any]]:
        """Atomically claim due active goals for one background round."""
        current = now or datetime.now(UTC)
        current_iso = current.astimezone(UTC).isoformat()
        lease_until = (
            current.astimezone(UTC) + timedelta(seconds=max(1.0, lease_seconds))
        ).isoformat()
        claimed: list[dict[str, Any]] = []
        with self._lock, self._connection:
            rows = self._connection.execute(
                """
                SELECT goal_id FROM goals
                WHERE status = 'active' AND auto_continue = 1
                  AND next_continue_at IS NOT NULL AND next_continue_at <= ?
                  AND (
                    continuation_status IN ('queued', 'deferred')
                    OR (continuation_status = 'running' AND lease_until <= ?)
                  )
                ORDER BY next_continue_at, created_at LIMIT ?
                """,
                (current_iso, current_iso, max(1, min(limit, 20))),
            ).fetchall()
            for row in rows:
                run_id = f"goalrun_{uuid4().hex}"
                cursor = self._connection.execute(
                    """
                    UPDATE goals SET continuation_status = 'running',
                        continuation_run_id = ?, lease_until = ?,
                        continuation_round = continuation_round + 1,
                        updated_at = ?
                    WHERE goal_id = ? AND status = 'active' AND auto_continue = 1
                      AND (
                        continuation_status IN ('queued', 'deferred')
                        OR (continuation_status = 'running' AND lease_until <= ?)
                      )
                    """,
                    (run_id, lease_until, current_iso, row["goal_id"], current_iso),
                )
                if cursor.rowcount != 1:
                    continue
                local_date = current.astimezone().date().isoformat()
                claimed_row = self._goal_row(row["goal_id"])
                daily_count = (
                    int(claimed_row["daily_round_count"]) + 1
                    if claimed_row["daily_round_date"] == local_date
                    else 1
                )
                self._connection.execute(
                    "UPDATE goals SET daily_round_count = ?, daily_round_date = ? "
                    "WHERE goal_id = ?",
                    (daily_count, local_date, row["goal_id"]),
                )
                goal = self._row_to_goal(self._goal_row(row["goal_id"]))
                self._event(
                    goal["goal_id"], goal["thread_id"], "continuation_claimed",
                    "runtime", "active", "active",
                    {"run_id": run_id, "round": goal["continuation_round"]},
                    current_iso,
                )
                claimed.append(goal)
        return claimed

    def defer_continuation(
        self,
        goal_id: str,
        run_id: str,
        *,
        delay_seconds: float,
        reason: str,
    ) -> bool:
        """Release one matching claim without allowing a stale worker to overwrite it."""
        now = datetime.now(UTC)
        now_iso = now.isoformat()
        auto_paused = False
        with self._lock, self._connection:
            row = self._goal_row(goal_id)
            if (
                row["status"] != "active"
                or row["continuation_run_id"] != run_id
            ):
                return False
            conditions = self._row_pause_conditions(row)
            if (
                "on_error" in conditions
                and reason not in _NON_DEFERRABLE_REASONS
            ):
                auto_paused = True
                self._connection.execute(
                    """
                    UPDATE goals SET status = 'paused', revision = revision + 1,
                        continuation_status = 'paused', next_continue_at = NULL,
                        lease_until = NULL, continuation_run_id = NULL, updated_at = ?
                    WHERE goal_id = ?
                    """,
                    (now_iso, goal_id),
                )
                self._event(
                    goal_id, row["thread_id"], "auto_paused", "runtime",
                    "active", "paused",
                    {
                        "condition": "on_error",
                        "run_id": run_id,
                        "reason": reason[:500],
                    },
                    now_iso,
                )
            else:
                next_at = self._schedule_next_iso(
                    now=now,
                    delay_seconds=delay_seconds,
                    quiet_hours=(
                        json.loads(row["quiet_hours_json"])
                        if row["quiet_hours_json"]
                        else None
                    ),
                )
                self._connection.execute(
                    """
                    UPDATE goals SET continuation_status = 'deferred',
                        next_continue_at = ?, lease_until = NULL,
                        continuation_run_id = NULL, updated_at = ?
                    WHERE goal_id = ?
                    """,
                    (next_at, now_iso, goal_id),
                )
                self._event(
                    goal_id, row["thread_id"], "continuation_deferred", "runtime",
                    "active", "active", {"run_id": run_id, "reason": reason[:500]},
                    now_iso,
                )
        if auto_paused:
            self._notify_schedule_changed()
        return True

    def record_audit(
        self,
        thread_id: str,
        *,
        run_id: str,
        decision: Literal["complete", "continue", "blocked"],
        reason: str,
        progress_sha256: str,
        evidence: list[dict[str, Any]],
        criterion_evidence: dict[str, list[int]] | None = None,
        continuation_delay_seconds: float = 1.0,
    ) -> dict[str, Any] | None:
        """Commit a validated completion decision and schedule the next round."""
        with self._lock, self._connection:
            row = self._current_row(thread_id, unfinished_only=True)
            if row is None or row["status"] != "active":
                return None
            claimed_run = str(row["continuation_run_id"] or "")
            if claimed_run and claimed_run != run_id:
                return self._row_to_goal(row)
            now = datetime.now(UTC)
            now_iso = now.isoformat()
            audit = {
                "decision": decision,
                "reason": reason[:2_000],
                "run_id": run_id,
                "criterion_evidence": criterion_evidence or {},
            }
            self._event(
                row["goal_id"], thread_id, "completion_audited", "runtime",
                "active", "active", audit, now_iso,
            )
            self._connection.execute(
                "UPDATE goals SET last_audit_json = ? WHERE goal_id = ?",
                (self._json(audit), row["goal_id"]),
            )
            if decision == "complete":
                return self.complete(
                    thread_id,
                    evidence=evidence,
                    reason=reason,
                    actor="agent_auditor",
                )
            delay_override: float | None = None
            if decision == "blocked":
                observed = self.observe_blocked(
                    thread_id,
                    reason=reason or "需要用户或外部状态变化",
                    run_id=run_id,
                    actor="agent_auditor",
                )
                if observed["status"] != "active":
                    return observed
                row = self._goal_row(row["goal_id"])
                if "on_blocked" in self._row_pause_conditions(row):
                    self._connection.execute(
                        """
                        UPDATE goals SET status = 'paused', revision = revision + 1,
                            continuation_status = 'paused', next_continue_at = NULL,
                            lease_until = NULL, continuation_run_id = NULL, updated_at = ?
                        WHERE goal_id = ?
                        """,
                        (now_iso, row["goal_id"]),
                    )
                    self._event(
                        row["goal_id"], thread_id, "auto_paused", "runtime",
                        "active", "paused",
                        {
                            "condition": "on_blocked",
                            "run_id": run_id,
                            "reason": reason[:500],
                        },
                        now_iso,
                    )
                    goal = self._row_to_goal(self._goal_row(row["goal_id"]))
                    self._notify_schedule_changed()
                    return goal
                # Identical blocked evidence must never accelerate the next
                # wake: back off exponentially while the block streak grows.
                streak = max(1, int(row["block_streak"]))
                base_delay = (
                    float(row["continuation_interval_seconds"])
                    if row["continuation_interval_seconds"] is not None
                    else continuation_delay_seconds
                )
                delay_override = min(3600.0, base_delay * (2 ** min(streak, 7)))

            max_consecutive = row["max_consecutive_rounds"]
            if (
                max_consecutive is not None
                and int(row["continuation_round"]) >= int(max_consecutive)
            ):
                block_reason = f"达到连续续跑轮次上限 {int(max_consecutive)}"
                self._connection.execute(
                    """
                    UPDATE goals SET status = 'blocked', terminal_reason = ?,
                        continuation_status = 'blocked', next_continue_at = NULL,
                        lease_until = NULL, continuation_run_id = NULL,
                        no_progress_streak = 0, last_progress_sha256 = ?, updated_at = ?
                    WHERE goal_id = ?
                    """,
                    (
                        block_reason, progress_sha256 or None,
                        now_iso, row["goal_id"],
                    ),
                )
                self._event(
                    row["goal_id"], thread_id, "round_limit_blocked",
                    "runtime", "active", "blocked",
                    {
                        "run_id": run_id,
                        "round": int(row["continuation_round"]),
                        "limit": int(max_consecutive),
                    },
                    now_iso,
                )
                goal = self._row_to_goal(self._goal_row(row["goal_id"]))
                self._notify_schedule_changed()
                return goal

            max_daily = row["max_daily_rounds"]
            if max_daily is not None:
                today = now.astimezone().date().isoformat()
                todays_rounds = (
                    int(row["daily_round_count"])
                    if row["daily_round_date"] == today
                    else 0
                )
                if todays_rounds >= int(max_daily):
                    tomorrow_local = (
                        now.astimezone() + timedelta(days=1)
                    ).replace(hour=0, minute=0, second=0, microsecond=0)
                    next_day_at = self._apply_quiet_hours(
                        tomorrow_local.astimezone(UTC),
                        (
                            json.loads(row["quiet_hours_json"])
                            if row["quiet_hours_json"]
                            else None
                        ),
                    ).isoformat()
                    self._connection.execute(
                        """
                        UPDATE goals SET continuation_status = 'deferred',
                            next_continue_at = ?, lease_until = NULL,
                            continuation_run_id = NULL, no_progress_streak = ?,
                            last_progress_sha256 = ?, updated_at = ?
                        WHERE goal_id = ?
                        """,
                        (
                            next_day_at, int(row["no_progress_streak"]),
                            progress_sha256 or None, now_iso, row["goal_id"],
                        ),
                    )
                    self._event(
                        row["goal_id"], thread_id, "daily_limit_deferred",
                        "runtime", "active", "active",
                        {
                            "run_id": run_id,
                            "rounds": todays_rounds,
                            "limit": int(max_daily),
                        },
                        now_iso,
                    )
                    goal = self._row_to_goal(self._goal_row(row["goal_id"]))
                    self._notify_schedule_changed()
                    return goal

            same_progress = bool(progress_sha256) and (
                str(row["last_progress_sha256"] or "") == progress_sha256
            )
            no_progress_streak = int(row["no_progress_streak"]) + 1 if same_progress else 1
            if no_progress_streak >= self.blocked_threshold:
                block_reason = "连续三轮没有新的可验证进展"
                self._connection.execute(
                    """
                    UPDATE goals SET status = 'blocked', terminal_reason = ?,
                        continuation_status = 'blocked', next_continue_at = NULL,
                        lease_until = NULL, continuation_run_id = NULL,
                        no_progress_streak = ?, last_progress_sha256 = ?, updated_at = ?
                    WHERE goal_id = ?
                    """,
                    (
                        block_reason, no_progress_streak, progress_sha256 or None,
                        now_iso, row["goal_id"],
                    ),
                )
                self._event(
                    row["goal_id"], thread_id, "no_progress_blocked",
                    "runtime", "active", "blocked",
                    {"run_id": run_id, "streak": no_progress_streak}, now_iso,
                )
                goal = self._row_to_goal(self._goal_row(row["goal_id"]))
                self._notify_schedule_changed()
                return goal

            if delay_override is not None:
                delay = delay_override
            elif row["continuation_interval_seconds"] is not None:
                delay = float(row["continuation_interval_seconds"])
            else:
                delay = continuation_delay_seconds
            next_at = self._schedule_next_iso(
                now=now,
                delay_seconds=delay,
                quiet_hours=(
                    json.loads(row["quiet_hours_json"])
                    if row["quiet_hours_json"]
                    else None
                ),
            )
            self._connection.execute(
                """
                UPDATE goals SET continuation_status = 'queued',
                    next_continue_at = ?, lease_until = NULL,
                    continuation_run_id = NULL, no_progress_streak = ?,
                    last_progress_sha256 = ?, updated_at = ?
                WHERE goal_id = ?
                """,
                (
                    next_at, no_progress_streak, progress_sha256 or None,
                    now_iso, row["goal_id"],
                ),
            )
            return self._row_to_goal(self._goal_row(row["goal_id"]))

    def erase_thread(self, thread_id: str) -> bool:
        """Erase goal content while retaining content-free lifecycle tombstones."""
        with self._lock, self._connection:
            rows = self._connection.execute(
                "SELECT goal_id FROM goals WHERE thread_id = ?", (thread_id,)
            ).fetchall()
            if not rows:
                return False
            now = self._now()
            self._connection.execute(
                """
                UPDATE goals SET objective = '[deleted]', success_criteria_json = '[]',
                    constraints_json = '[]', status = 'cleared', terminal_reason = NULL,
                    evidence_json = '[]', last_run_id = NULL, last_run_status = NULL,
                    block_streak = 0, last_block_reason = NULL, cleared_at = ?, updated_at = ?
                    , continuation_status = 'cleared', next_continue_at = NULL,
                    lease_until = NULL, continuation_run_id = NULL,
                    no_progress_streak = 0, last_progress_sha256 = NULL,
                    last_audit_json = '{}', continuation_interval_seconds = NULL,
                    quiet_hours_json = NULL, max_consecutive_rounds = NULL,
                    max_daily_rounds = NULL, pause_conditions_json = NULL,
                    daily_round_count = 0, daily_round_date = NULL
                WHERE thread_id = ?
                """,
                (now, now, thread_id),
            )
            self._connection.execute(
                "UPDATE goal_events SET payload_json = '{}' WHERE thread_id = ?",
                (thread_id,),
            )
            self._connection.execute(
                "DELETE FROM goal_handoff_exports WHERE thread_id = ?",
                (thread_id,),
            )
            return True

    def close(self) -> None:
        with self._lock:
            self._connection.close()

    def _transition(
        self,
        thread_id: str,
        target: GoalStatus,
        *,
        actor: str,
        allowed_from: set[str],
        event_type: str | None = None,
        reset_block_streak: bool = False,
        terminal_reason: str | None = None,
        evidence: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        with self._lock, self._connection:
            row = self._require_unfinished(thread_id)
            if row["status"] not in allowed_from:
                raise GoalTransitionError(
                    f"Cannot transition goal from {row['status']} to {target}"
                )
            now = self._now()
            completed_at = now if target == "complete" else None
            cleared_at = now if target == "cleared" else None
            next_epoch = int(row["block_epoch"]) + (1 if row["status"] == "blocked" and target == "active" else 0)
            if target == "active":
                resume_at = self._apply_quiet_hours(
                    datetime.now(UTC),
                    (
                        json.loads(row["quiet_hours_json"])
                        if row["quiet_hours_json"]
                        else None
                    ),
                ).isoformat()
            else:
                resume_at = None
            self._connection.execute(
                """
                UPDATE goals SET status = ?, revision = revision + 1,
                    block_streak = ?, block_epoch = ?, last_block_reason = ?,
                    terminal_reason = ?,
                    evidence_json = ?, completed_at = ?, cleared_at = ?,
                    continuation_status = ?, next_continue_at = ?,
                    lease_until = NULL, continuation_run_id = NULL,
                    no_progress_streak = ?, last_progress_sha256 = ?, updated_at = ?
                WHERE goal_id = ?
                """,
                (
                    target,
                    0 if reset_block_streak else row["block_streak"],
                    next_epoch,
                    None if reset_block_streak else row["last_block_reason"],
                    terminal_reason,
                    self._json(evidence or []),
                    completed_at,
                    cleared_at,
                    (
                        "queued" if target == "active" else target
                    ),
                    resume_at,
                    0 if reset_block_streak else row["no_progress_streak"],
                    None if reset_block_streak else row["last_progress_sha256"],
                    now,
                    row["goal_id"],
                ),
            )
            self._event(
                row["goal_id"], thread_id, event_type or target, actor,
                row["status"], target,
                {"reason": terminal_reason, "evidence": evidence or []}, now,
            )
            goal = self._row_to_goal(self._goal_row(row["goal_id"]))
        self._notify_schedule_changed()
        return goal

    def _require_unfinished(self, thread_id: str) -> sqlite3.Row:
        row = self._current_row(thread_id, unfinished_only=True)
        if row is None:
            raise GoalTransitionError("Thread has no unfinished goal")
        return row

    def _current_row(self, thread_id: str, *, unfinished_only: bool) -> sqlite3.Row | None:
        condition = "AND status IN ('active', 'paused', 'blocked')" if unfinished_only else ""
        return self._connection.execute(
            f"SELECT * FROM goals WHERE thread_id = ? {condition} "
            "ORDER BY updated_at DESC, rowid DESC LIMIT 1",
            (thread_id,),
        ).fetchone()

    def _goal_row(self, goal_id: str) -> sqlite3.Row:
        row = self._connection.execute(
            "SELECT * FROM goals WHERE goal_id = ?", (goal_id,)
        ).fetchone()
        if row is None:
            raise KeyError(goal_id)
        return row

    def _event(
        self,
        goal_id: str,
        thread_id: str,
        event_type: str,
        actor: str,
        from_status: str | None,
        to_status: str | None,
        payload: dict[str, Any],
        created_at: str,
    ) -> None:
        self._connection.execute(
            """
            INSERT INTO goal_events (
                event_id, goal_id, thread_id, event_type, actor,
                from_status, to_status, payload_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                f"goal_event_{uuid4().hex}", goal_id, thread_id, event_type,
                actor, from_status, to_status, self._json(payload), created_at,
            ),
        )

    @staticmethod
    def _row_to_goal(row: sqlite3.Row) -> dict[str, Any]:
        goal = dict(row)
        goal["success_criteria"] = json.loads(goal.pop("success_criteria_json"))
        goal["constraints"] = json.loads(goal.pop("constraints_json"))
        goal["evidence"] = json.loads(goal.pop("evidence_json"))
        goal["last_audit"] = json.loads(goal.pop("last_audit_json") or "{}")
        goal["auto_continue"] = bool(goal["auto_continue"])
        quiet_raw = goal.pop("quiet_hours_json")
        goal["quiet_hours"] = json.loads(quiet_raw) if quiet_raw else None
        conditions_raw = goal.pop("pause_conditions_json")
        goal["pause_conditions"] = (
            json.loads(conditions_raw) if conditions_raw else None
        )
        return goal

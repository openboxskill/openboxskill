"""Codex-compatible plugin lifecycle hooks with hash-bound trust and audit."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import secrets
import signal
import sqlite3
import subprocess
import threading
import tomllib
from copy import deepcopy
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from time import monotonic
from typing import Any
from uuid import uuid4

from capabilities.org_plugin_policy import empty_effective_policy
from capabilities.plugins import MAX_COMPONENT_BYTES, PluginError, PluginManager
from core.safety.trust import redact_data, redact_text

HOOK_EVENTS = {
    "SessionStart", "SessionEnd", "SubagentStart", "SubagentStop",
    "UserPromptSubmit", "PreToolUse", "PermissionRequest", "PostToolUse",
    "PreCompact", "PostCompact", "Stop",
}
MATCHED_EVENTS = {
    "SessionStart", "SessionEnd", "SubagentStart", "SubagentStop",
    "PreToolUse", "PermissionRequest", "PostToolUse", "PreCompact", "PostCompact",
}
CONTROL_EVENTS = {"PreToolUse", "PermissionRequest", "PostToolUse"}
MAX_HOOKS = 500
MAX_COMMAND = 8_000
MAX_HOOK_OUTPUT = 256 * 1024
MAX_HOOK_INPUT = 512 * 1024
MAX_TIMEOUT = 600.0
DEBUG_PREVIEW_SECONDS = 600
MAX_DEBUG_SAMPLE_BYTES = 20 * 1024


@dataclass(frozen=True, slots=True)
class HookRun:
    hook_id: str
    event: str
    status: str
    duration_ms: int
    exit_code: int | None
    timed_out: bool
    output: dict[str, Any]
    stdout: str
    stderr: str


class HookManager:
    """Discover, review, execute, and audit plugin-bundled command hooks."""

    def __init__(
        self,
        database: str | Path,
        *,
        plugin_manager: PluginManager,
        data_root: str | Path,
        user_config_root: str | Path | None = None,
        managed_config_paths: list[str | Path] | None = None,
    ) -> None:
        self.database = Path(database)
        self.database.parent.mkdir(parents=True, exist_ok=True)
        self.plugin_manager = plugin_manager
        self.data_root = Path(data_root).expanduser().resolve()
        self.data_root.mkdir(parents=True, exist_ok=True)
        self.user_config_root = Path(
            user_config_root or Path.home() / ".codex"
        ).expanduser().resolve()
        self.managed_config_paths = [
            Path(item).expanduser().resolve() for item in (managed_config_paths or [])
        ]
        self._background: dict[str, set[asyncio.Task[None]]] = {}
        self._background_slots: dict[str, asyncio.Semaphore] = {}
        self._active_sessions: set[str] = set()
        self._discovery_cache: dict[str, list[dict[str, Any]]] = {}
        self._cache_lock = threading.Lock()
        # Optional organization plugin/Hook policy provider (task 09); it can
        # only tighten local trust and execution, never widen them.
        self.org_policy_provider: Any = None
        with self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS hook_state (
                    hook_id TEXT PRIMARY KEY,
                    trusted_definition_hash TEXT,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS hook_events (
                    event_id TEXT PRIMARY KEY,
                    hook_id TEXT NOT NULL,
                    plugin_id TEXT NOT NULL,
                    definition_hash TEXT NOT NULL,
                    hook_event TEXT NOT NULL,
                    outcome TEXT NOT NULL,
                    duration_ms INTEGER NOT NULL,
                    exit_code INTEGER,
                    timed_out INTEGER NOT NULL,
                    input_sha256 TEXT NOT NULL,
                    output_sha256 TEXT NOT NULL,
                    created_at TEXT NOT NULL
                    , execution_kind TEXT NOT NULL DEFAULT 'lifecycle'
                );
                CREATE INDEX IF NOT EXISTS idx_hook_events_created
                    ON hook_events(created_at DESC);
                CREATE TABLE IF NOT EXISTS hook_sessions (
                    session_id TEXT PRIMARY KEY,
                    started_at TEXT NOT NULL,
                    last_seen_at TEXT NOT NULL,
                    ended_at TEXT
                );
                CREATE TABLE IF NOT EXISTS hook_layer_state (
                    layer_id TEXT PRIMARY KEY,
                    trusted_fingerprint TEXT,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS hook_debug_previews (
                    token_sha256 TEXT PRIMARY KEY,
                    hook_id TEXT NOT NULL,
                    definition_hash TEXT NOT NULL,
                    project_sha256 TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    matcher_value TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    used_at TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_hook_debug_expiry
                    ON hook_debug_previews(expires_at);
                """
            )
            event_columns = {
                str(row["name"])
                for row in connection.execute("PRAGMA table_info(hook_events)")
            }
            if "execution_kind" not in event_columns:
                connection.execute(
                    "ALTER TABLE hook_events ADD COLUMN execution_kind TEXT "
                    "NOT NULL DEFAULT 'lifecycle'"
                )

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database, timeout=30)
        connection.row_factory = sqlite3.Row
        return connection

    @staticmethod
    def _now() -> str:
        return datetime.now(UTC).isoformat()

    def set_org_policy_provider(self, provider: Any) -> None:
        """Install a zero-arg callable returning the effective org plugin policy."""
        self.org_policy_provider = provider

    def _org_policy(self) -> dict[str, Any]:
        if self.org_policy_provider is None:
            return empty_effective_policy()
        policy = self.org_policy_provider()
        return policy if isinstance(policy, dict) else empty_effective_policy()

    @staticmethod
    def _apply_org_hook_policy(
        definition: dict[str, Any], policy: dict[str, Any]
    ) -> None:
        """Organization kill-switches; managed (organization-owned) hooks exempt."""
        definition.setdefault("org_status", None)
        if policy.get("status") == "none":
            return
        if definition.get("load_error") or definition.get("managed"):
            return
        if definition.get("handler_type") != "command":
            return
        kind = definition.get("source_kind")
        if kind in {"user", "project"} and policy["disable_command_hooks"]:
            definition["effective_enabled"] = False
            definition["org_status"] = "org_command_hooks_disabled"
        elif (
            kind == "plugin"
            and policy["allowed_component_types"] is not None
            and "hooks" not in policy["allowed_component_types"]
        ):
            definition["effective_enabled"] = False
            definition["org_status"] = "org_component_denied"

    def discover(
        self,
        *,
        project_root: str | Path | None = None,
        refresh: bool = True,
    ) -> list[dict[str, Any]]:
        project = Path(project_root).resolve() if project_root else None
        org_policy = self._org_policy()
        cache_key = (
            f"{str(project or '<none>').casefold()}|org:{org_policy.get('token', '')}"
        )
        with self._cache_lock:
            if not refresh and cache_key in self._discovery_cache:
                return deepcopy(self._discovery_cache[cache_key])
            result: list[dict[str, Any]] = []
            result.extend(self._config_definitions(self.user_config_root, "user"))
            if project is not None:
                result.extend(self._config_definitions(project / ".codex", "project"))
            for managed_path in self.managed_config_paths:
                root = managed_path if managed_path.is_dir() else managed_path.parent
                result.extend(
                    self._config_definitions(
                        root,
                        "managed",
                        explicit_path=managed_path if managed_path.is_file() else None,
                    )
                )
            for plugin in self.plugin_manager.discover():
                try:
                    definitions = self._plugin_definitions(plugin)
                except (OSError, ValueError, json.JSONDecodeError, PluginError) as exc:
                    result.append(
                        {
                            "id": f"invalid:{plugin['id']}",
                            "plugin_id": plugin["id"],
                            "plugin_name": plugin["name"],
                            "event": "Invalid",
                            "source": plugin["manifest_path"],
                            "definition_hash": "",
                            "trust_status": "invalid",
                            "effective_enabled": False,
                            "load_error": str(exc)[:500],
                            "source_kind": "plugin",
                            "managed": False,
                        }
                    )
                    continue
                for definition in definitions:
                    state = self._state(definition["id"])
                    trusted_hash = state.get("trusted_definition_hash") if state else None
                    supported = definition.get("handler_type") == "command"
                    trust_status = "review" if supported else "unsupported"
                    if supported and trusted_hash:
                        trust_status = (
                            "trusted"
                            if trusted_hash == definition["definition_hash"]
                            else "modified"
                        )
                    individually_enabled = bool(state is None or state.get("enabled"))
                    definition.update(
                        {
                            "plugin_name": plugin["name"],
                            "plugin_version": plugin["version"],
                            "plugin_enabled": plugin["effective_enabled"],
                            "plugin_trust_status": plugin["trust_status"],
                            "source_kind": "plugin",
                            "managed": False,
                            "layer_warning": None,
                            "trust_status": trust_status,
                            "enabled": individually_enabled,
                            "effective_enabled": bool(
                                plugin["effective_enabled"]
                                and individually_enabled
                                and trust_status == "trusted"
                                and supported
                            ),
                        }
                    )
                    result.append(definition)
                    if len(result) >= MAX_HOOKS:
                        return self._cache_discovery(cache_key, result)
            return self._cache_discovery(cache_key, result)

    def invalidate(self) -> None:
        with self._cache_lock:
            self._discovery_cache.clear()

    def _cache_discovery(
        self, cache_key: str, result: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        org_policy = self._org_policy()
        for definition in result:
            self._apply_org_hook_policy(definition, org_policy)
        self._discovery_cache[cache_key] = deepcopy(result)
        return result

    def get(
        self, hook_id: str, *, project_root: str | Path | None = None
    ) -> dict[str, Any]:
        matches = [
            hook for hook in self.discover(project_root=project_root)
            if hook["id"] == hook_id
        ]
        if len(matches) != 1:
            raise KeyError(hook_id)
        return matches[0]

    def set_state(
        self,
        hook_id: str,
        *,
        trusted: bool | None = None,
        enabled: bool | None = None,
        project_root: str | Path | None = None,
    ) -> dict[str, Any]:
        hook = self.get(hook_id, project_root=project_root)
        if hook.get("load_error"):
            raise PluginError("Invalid hook definitions cannot be trusted")
        if hook.get("handler_type") != "command":
            raise PluginError("Only command Hook handlers can be enabled or trusted")
        if hook.get("managed"):
            raise PluginError("Managed hooks cannot be changed by the user")
        if trusted or enabled:
            policy = self._org_policy()
            if policy["new_trust_blocked"]:
                raise PluginError(
                    "Organization policy is not currently verified; "
                    "new Hook trust is blocked"
                )
            if (
                policy["disable_command_hooks"]
                and hook.get("source_kind") in {"user", "project"}
            ):
                raise PluginError(
                    "Organization policy disables non-managed command Hooks"
                )
        current = self._state(hook_id) or {}
        trusted_hash = current.get("trusted_definition_hash")
        if trusted is True:
            trusted_hash = hook["definition_hash"]
        elif trusted is False:
            trusted_hash = None
        next_enabled = bool(current.get("enabled", 1) if enabled is None else enabled)
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO hook_state VALUES (?, ?, ?, ?) "
                "ON CONFLICT(hook_id) DO UPDATE SET "
                "trusted_definition_hash=excluded.trusted_definition_hash, "
                "enabled=excluded.enabled, updated_at=excluded.updated_at",
                (hook_id, trusted_hash, int(next_enabled), self._now()),
            )
        self.invalidate()
        return self.get(hook_id, project_root=project_root)

    def set_project_layer_trusted(
        self,
        project_root: str | Path,
        trusted: bool,
    ) -> dict[str, Any]:
        root = Path(project_root).resolve()
        layer = self._layer_identity(root / ".codex", "project")
        if not layer["present"]:
            raise KeyError("Project hook layer not found")
        fingerprint = layer["fingerprint"] if trusted else None
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO hook_layer_state VALUES (?, ?, ?) "
                "ON CONFLICT(layer_id) DO UPDATE SET "
                "trusted_fingerprint=excluded.trusted_fingerprint, "
                "updated_at=excluded.updated_at",
                (layer["id"], fingerprint, self._now()),
            )
        self.invalidate()
        return self.project_layer(root)

    def project_layer(self, project_root: str | Path) -> dict[str, Any]:
        root = Path(project_root).resolve()
        layer = self._layer_identity(root / ".codex", "project")
        trusted = self._layer_trusted_fingerprint(layer["id"])
        status = "absent"
        if layer["present"]:
            status = "trusted" if trusted == layer["fingerprint"] else (
                "modified" if trusted else "review"
            )
        return {**layer, "trust_status": status, "effective": status == "trusted"}

    def events(self, limit: int = 100) -> list[dict[str, Any]]:
        bounded = max(1, min(int(limit), 500))
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM hook_events ORDER BY created_at DESC LIMIT ?", (bounded,)
            ).fetchall()
        return [dict(row) for row in rows]

    def debug_preview(
        self,
        hook_id: str,
        *,
        project_root: str | Path,
        matcher_value: str = "",
        sample_input: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Create one hash-bound, expiring preview for a single effective Hook."""
        self._org_debug_gate()
        project = Path(project_root).resolve()
        hook = self.get(hook_id, project_root=project)
        self._debuggable(hook, matcher_value)
        self._validate_debug_sample(sample_input or {})
        sample = redact_data(sample_input or {})
        encoded_sample = json.dumps(
            sample, ensure_ascii=False, separators=(",", ":"), default=str
        ).encode("utf-8")
        if len(encoded_sample) > MAX_DEBUG_SAMPLE_BYTES:
            raise PluginError("Hook debug sample exceeds safety limits")
        payload = self._debug_payload(hook, project, matcher_value, sample)
        token = secrets.token_urlsafe(32)
        token_hash = hashlib.sha256(token.encode()).hexdigest()
        expires = datetime.now(UTC) + timedelta(seconds=DEBUG_PREVIEW_SECONDS)
        project_hash = hashlib.sha256(str(project).casefold().encode()).hexdigest()
        with self._connect() as connection:
            now = self._now()
            connection.execute(
                "DELETE FROM hook_debug_previews WHERE expires_at < ? OR used_at IS NOT NULL",
                (now,),
            )
            connection.execute(
                "INSERT INTO hook_debug_previews VALUES (?, ?, ?, ?, ?, ?, ?, NULL)",
                (
                    token_hash, hook_id, hook["definition_hash"], project_hash,
                    json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
                    matcher_value, expires.isoformat(),
                ),
            )
        return {
            "preview_token": token,
            "expires_at": expires.isoformat(),
            "hook_id": hook_id,
            "event": hook["event"],
            "definition_hash": hook["definition_hash"],
            "source_kind": hook["source_kind"],
            "matcher": hook.get("matcher") or "",
            "matcher_value": matcher_value,
            "payload": payload,
            "command": hook.get("command_windows") or hook["command"],
            "timeout": hook["timeout"],
        }

    async def debug_execute(
        self,
        preview_token: str,
        *,
        project_root: str | Path,
    ) -> dict[str, Any]:
        """Consume one preview and synchronously run exactly its unchanged Hook."""
        self._org_debug_gate()
        project = Path(project_root).resolve()
        token_hash = hashlib.sha256(preview_token.encode()).hexdigest()
        project_hash = hashlib.sha256(str(project).casefold().encode()).hexdigest()
        now = self._now()
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM hook_debug_previews WHERE token_sha256 = ?",
                (token_hash,),
            ).fetchone()
            if row is None or row["used_at"] is not None or row["expires_at"] < now:
                raise PluginError("Hook debug preview expired or was already used")
            if not secrets.compare_digest(row["project_sha256"], project_hash):
                raise PluginError("Hook debug preview belongs to a different project")
            claimed = connection.execute(
                "UPDATE hook_debug_previews SET used_at = ? "
                "WHERE token_sha256 = ? AND used_at IS NULL",
                (now, token_hash),
            )
            if claimed.rowcount != 1:
                raise PluginError("Hook debug preview was already used")
        hook = self.get(row["hook_id"], project_root=project)
        if hook["definition_hash"] != row["definition_hash"]:
            raise PluginError("Hook definition changed after debug preview")
        self._debuggable(hook, row["matcher_value"])
        payload = json.loads(row["payload_json"])
        run = await asyncio.to_thread(
            self._execute_safely, hook, payload, project, execution_kind="debug"
        )
        return {
            "hook_id": run.hook_id,
            "event": run.event,
            "status": run.status,
            "duration_ms": run.duration_ms,
            "exit_code": run.exit_code,
            "timed_out": run.timed_out,
            "output": redact_data(run.output),
            "stdout": redact_text(run.stdout)[:12_000],
            "stderr": redact_text(run.stderr)[:12_000],
            "control_effects_applied": False,
        }

    def _org_debug_gate(self) -> None:
        """Organization policy can disable the debugger outright (fail closed)."""
        policy = self._org_policy()
        if policy["disable_hook_debugger"] or policy["new_trust_blocked"]:
            raise PluginError("Hook debugger is disabled by organization policy")

    def _debuggable(self, hook: dict[str, Any], matcher_value: str) -> None:
        if hook.get("handler_type") != "command":
            raise PluginError("Only command Hook handlers can be debugged")
        if not hook.get("effective_enabled"):
            raise PluginError("Hook must be trusted and enabled before debugging")
        if not self._matches(hook, matcher_value):
            raise PluginError("Debug matcher value does not match this Hook")

    @staticmethod
    def _validate_debug_sample(value: Any, *, depth: int = 0) -> int:
        if depth > 8:
            raise PluginError("Hook debug sample nesting exceeds safety limits")
        if isinstance(value, dict):
            if len(value) > 100:
                raise PluginError("Hook debug sample has too many fields")
            total = len(value)
            for key, item in value.items():
                if len(str(key)) > 200:
                    raise PluginError("Hook debug sample field name is too long")
                total += HookManager._validate_debug_sample(item, depth=depth + 1)
        elif isinstance(value, list):
            if len(value) > 100:
                raise PluginError("Hook debug sample has too many items")
            total = len(value) + sum(
                HookManager._validate_debug_sample(item, depth=depth + 1)
                for item in value
            )
        elif value is not None and not isinstance(value, (str, bool, int, float)):
            raise PluginError("Hook debug sample contains an unsupported value")
        else:
            total = 1
        if total > 500:
            raise PluginError("Hook debug sample is too complex")
        return total

    @staticmethod
    def _debug_payload(
        hook: dict[str, Any], project: Path, matcher_value: str,
        sample: dict[str, Any],
    ) -> dict[str, Any]:
        event = hook["event"]
        payload: dict[str, Any] = {
            "session_id": "hook-debug-preview",
            "cwd": str(project),
            "hook_event_name": event,
            "debug": True,
        }
        if event == "UserPromptSubmit":
            payload["prompt"] = str(sample.get("prompt") or "Hook debug sample")[:2_000]
        elif event in {"PreToolUse", "PermissionRequest", "PostToolUse"}:
            payload.update(
                tool_name=str(sample.get("tool_name") or matcher_value or "debug_tool")[:200],
                tool_input=sample.get("tool_input") if isinstance(sample.get("tool_input"), dict) else {},
            )
            if event == "PostToolUse":
                payload["tool_response"] = sample.get("tool_response", {"status": "debug"})
        else:
            payload["reason"] = str(sample.get("reason") or matcher_value or "debug")[:500]
        return payload

    async def run(
        self,
        event: str,
        payload: dict[str, Any],
        *,
        cwd: str | Path,
        matcher_value: str = "",
        session_id: str = "",
    ) -> list[HookRun]:
        if event not in HOOK_EVENTS:
            raise ValueError(f"Unsupported hook event: {event}")
        hooks = [
            hook for hook in self.discover(
                project_root=cwd, refresh=False
            )
            if hook.get("event") == event
            and hook.get("effective_enabled")
            and self._matches(hook, matcher_value)
        ]
        source_changed = any(
            (
                self.plugin_manager.fingerprint_path(hook["plugin_root"])
                if hook.get("source_kind") == "plugin"
                else self._layer_identity(
                    Path(hook["plugin_root"]),
                    hook["source_kind"],
                    explicit_path=(
                        Path(hook["layer_explicit_path"])
                        if hook.get("layer_explicit_path")
                        else None
                    ),
                )["fingerprint"]
            ) != hook["plugin_fingerprint"]
            for hook in {
                (item["source_kind"], item["plugin_id"]): item for item in hooks
            }.values()
        )
        if hooks and source_changed:
            self.invalidate()
            hooks = [
                hook for hook in self.discover(project_root=cwd, refresh=True)
                if hook.get("event") == event
                and hook.get("effective_enabled")
                and self._matches(hook, matcher_value)
            ]
        synchronous = [hook for hook in hooks if not hook["async"] or event == "SessionEnd"]
        background = [hook for hook in hooks if hook not in synchronous]
        tasks = [
            asyncio.to_thread(self._execute_safely, hook, payload, Path(cwd).resolve())
            for hook in synchronous
        ]
        results = list(await asyncio.gather(*tasks)) if tasks else []
        for hook in background:
            self._schedule_background(session_id or str(payload.get("session_id") or ""), hook, payload, Path(cwd).resolve())
        return results

    async def end_session(self, session_id: str) -> None:
        tasks = self._background.pop(session_id, set())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._background_slots.pop(session_id, None)

    async def finish_session(
        self,
        session_id: str,
        *,
        cwd: str | Path,
        reason: str,
    ) -> list[HookRun]:
        """Run advisory SessionEnd hooks, persist the boundary, and drain background work."""
        with self._connect() as connection:
            row = connection.execute(
                "SELECT ended_at FROM hook_sessions WHERE session_id=?", (session_id,)
            ).fetchone()
        if row is not None and row["ended_at"]:
            await self.end_session(session_id)
            return []
        resolved_cwd = Path(cwd).resolve()
        payload = {
            "session_id": session_id,
            "transcript_path": None,
            "cwd": str(resolved_cwd),
            "hook_event_name": "SessionEnd",
            "reason": reason,
        }
        try:
            try:
                return await self.run(
                    "SessionEnd",
                    payload,
                    cwd=resolved_cwd,
                    matcher_value=reason,
                    session_id=session_id,
                )
            except Exception:  # noqa: BLE001 - lifecycle cleanup cannot block archive/delete
                return []
        finally:
            self.mark_session_ended(session_id)
            await self.end_session(session_id)

    def begin_session(self, session_id: str) -> str | None:
        """Claim one SessionStart per runtime manager, preserving resume evidence."""
        if not session_id:
            return None
        if session_id in self._active_sessions:
            return None
        with self._connect() as connection:
            row = connection.execute(
                "SELECT ended_at FROM hook_sessions WHERE session_id=?", (session_id,)
            ).fetchone()
            now = self._now()
            if row is None:
                source = "startup"
                connection.execute(
                    "INSERT INTO hook_sessions VALUES (?, ?, ?, NULL)",
                    (session_id, now, now),
                )
            else:
                source = "resume"
                connection.execute(
                    "UPDATE hook_sessions SET last_seen_at=?, ended_at=NULL WHERE session_id=?",
                    (now, session_id),
                )
        self._active_sessions.add(session_id)
        return source

    def mark_session_ended(self, session_id: str) -> None:
        with self._connect() as connection:
            now = self._now()
            connection.execute(
                "INSERT INTO hook_sessions VALUES (?, ?, ?, ?) "
                "ON CONFLICT(session_id) DO UPDATE SET "
                "last_seen_at=excluded.last_seen_at, ended_at=excluded.ended_at",
                (session_id, now, now, now),
            )
        self._active_sessions.discard(session_id)

    @staticmethod
    def context(results: list[HookRun], event: str) -> tuple[str, str | None]:
        contexts: list[str] = []
        stop_reason = None
        for run in results:
            if run.status not in {"succeeded", "blocked"}:
                continue
            output = run.output
            specific = output.get("hookSpecificOutput")
            if isinstance(specific, dict) and specific.get("hookEventName") == event:
                value = specific.get("additionalContext")
                if isinstance(value, str) and value.strip():
                    contexts.append(value.strip())
            direct = output.get("additionalContext")
            if isinstance(direct, str) and direct.strip():
                contexts.append(direct.strip())
            message = output.get("systemMessage")
            if isinstance(message, str) and message.strip():
                contexts.append(message.strip())
            if output.get("continue") is False:
                stop_reason = str(output.get("stopReason") or "Stopped by lifecycle hook")[:500]
        return "\n".join(contexts)[:80_000], stop_reason

    @staticmethod
    def pre_tool_decision(
        results: list[HookRun], original: Any
    ) -> tuple[str, Any, str, str]:
        """Return decision, effective input, reason, and bounded context."""
        denials: list[str] = []
        rewrites: list[Any] = []
        contexts: list[str] = []
        for run in results:
            if run.status == "blocked":
                denials.append(run.stderr.strip() or "Tool blocked by hook")
                continue
            if run.status != "succeeded":
                continue
            output = run.output
            specific = output.get("hookSpecificOutput")
            if not isinstance(specific, dict):
                specific = {}
            decision = specific.get("permissionDecision")
            if decision == "deny" or output.get("decision") == "block":
                denials.append(
                    str(
                        specific.get("permissionDecisionReason")
                        or output.get("reason")
                        or "Tool blocked by hook"
                    )[:500]
                )
            if decision == "allow" and "updatedInput" in specific:
                rewrites.append(specific["updatedInput"])
            context = specific.get("additionalContext")
            if isinstance(context, str) and context.strip():
                contexts.append(context.strip())
            message = output.get("systemMessage")
            if isinstance(message, str) and message.strip():
                contexts.append(message.strip())
        if denials:
            return "deny", original, "; ".join(denials)[:1_000], "\n".join(contexts)[:20_000]
        if rewrites:
            canonical = {
                json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
                for value in rewrites
            }
            if len(canonical) != 1:
                return "deny", original, "Conflicting hook input rewrites", "\n".join(contexts)[:20_000]
            return "rewrite", rewrites[0], "", "\n".join(contexts)[:20_000]
        return "allow", original, "", "\n".join(contexts)[:20_000]

    @staticmethod
    def permission_decision(results: list[HookRun]) -> tuple[str, str]:
        decisions: list[tuple[str, str]] = []
        for run in results:
            if run.status == "blocked":
                decisions.append(("deny", run.stderr.strip() or "Denied by hook"))
                continue
            if run.status != "succeeded":
                continue
            specific = run.output.get("hookSpecificOutput")
            if not isinstance(specific, dict):
                continue
            decision = specific.get("decision")
            if not isinstance(decision, dict):
                continue
            behavior = str(decision.get("behavior") or "")
            if behavior in {"allow", "deny"}:
                decisions.append((behavior, str(decision.get("message") or "")[:500]))
        denied = next((reason for decision, reason in decisions if decision == "deny"), None)
        if denied is not None:
            return "deny", denied or "Denied by permission hook"
        if any(decision == "allow" for decision, _reason in decisions):
            return "allow", "Allowed by trusted permission hook"
        return "defer", ""

    @staticmethod
    def post_tool_feedback(results: list[HookRun]) -> tuple[bool, str, str]:
        blocked = False
        reasons: list[str] = []
        contexts: list[str] = []
        for run in results:
            if run.status == "blocked":
                blocked = True
                reasons.append(run.stderr.strip() or "Tool result blocked by hook")
                continue
            if run.status != "succeeded":
                continue
            output = run.output
            if output.get("decision") == "block" or output.get("continue") is False:
                blocked = True
                reasons.append(str(output.get("reason") or output.get("stopReason") or "Tool result blocked by hook")[:500])
            specific = output.get("hookSpecificOutput")
            if isinstance(specific, dict):
                context = specific.get("additionalContext")
                if isinstance(context, str) and context.strip():
                    contexts.append(context.strip())
        return blocked, "; ".join(reasons)[:1_000], "\n".join(contexts)[:20_000]

    def _schedule_background(
        self, session_id: str, hook: dict[str, Any], payload: dict[str, Any], cwd: Path
    ) -> None:
        slots = 8
        org_cap = self._org_policy().get("hook_background_concurrency_max")
        if org_cap is not None:
            # Organization caps only tighten the background concurrency budget.
            slots = min(slots, int(org_cap))
        semaphore = self._background_slots.setdefault(
            session_id, asyncio.Semaphore(slots)
        )

        async def execute() -> None:
            async with semaphore:
                await asyncio.to_thread(self._execute_safely, hook, payload, cwd)

        task = asyncio.create_task(execute())
        tasks = self._background.setdefault(session_id, set())
        tasks.add(task)
        task.add_done_callback(tasks.discard)

    @staticmethod
    def _matches(hook: dict[str, Any], value: str) -> bool:
        if hook["event"] not in MATCHED_EVENTS:
            return True
        matcher = hook.get("matcher") or ""
        return not matcher or matcher == "*" or re.search(matcher, value) is not None

    def _execute(
        self,
        hook: dict[str, Any],
        payload: dict[str, Any],
        cwd: Path,
        *,
        execution_kind: str = "lifecycle",
    ) -> HookRun:
        encoded = json.dumps(
            payload, ensure_ascii=False, separators=(",", ":"), default=str
        ).encode("utf-8")
        if len(encoded) > MAX_HOOK_INPUT:
            raise PluginError("Hook input exceeds safety limits")
        command = hook.get("command_windows") if os.name == "nt" else None
        command = command or hook["command"]
        environment = self._environment(hook)
        creationflags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
        started = monotonic()
        timeout = hook["timeout"]
        org_cap = self._org_policy().get("hook_timeout_max_seconds")
        if org_cap is not None:
            # Organization caps only tighten; they can never extend a timeout.
            timeout = min(timeout, float(org_cap))
        process = subprocess.Popen(
            command,
            cwd=cwd,
            env=environment,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=creationflags,
            start_new_session=os.name != "nt",
            shell=True,
            executable=(os.environ.get("COMSPEC", "cmd.exe") if os.name == "nt" else "/bin/sh"),
        )
        stdout_bytes, stderr_bytes, timed_out, output_limited = self._communicate_bounded(
            process,
            encoded,
            timeout=timeout,
        )
        stdout = stdout_bytes.decode("utf-8", errors="replace")
        stderr = stderr_bytes.decode("utf-8", errors="replace")
        output: dict[str, Any] = {}
        status = "timeout" if timed_out else "output_limit" if output_limited else "succeeded"
        if not timed_out and not output_limited and process.returncode == 2:
            status = "blocked"
        elif not timed_out and not output_limited and process.returncode != 0:
            status = "failed"
        elif status == "succeeded" and stdout.strip():
            try:
                parsed = json.loads(stdout)
                output = parsed if isinstance(parsed, dict) else {}
                if not isinstance(parsed, dict):
                    status = "failed"
            except json.JSONDecodeError:
                if hook["event"] in {"SessionStart", "SubagentStart"}:
                    output = {"additionalContext": stdout[: hook["additional_context_limit"] * 4]}
                else:
                    status = "failed"
        duration = int((monotonic() - started) * 1000)
        run = HookRun(
            hook_id=hook["id"], event=hook["event"], status=status,
            duration_ms=duration, exit_code=process.returncode, timed_out=timed_out,
            output=output, stdout=stdout, stderr=stderr,
        )
        self._audit(
            hook, run, encoded, stdout_bytes + b"\0" + stderr_bytes,
            execution_kind=execution_kind,
        )
        return run

    def _execute_safely(
        self,
        hook: dict[str, Any],
        payload: dict[str, Any],
        cwd: Path,
        *,
        execution_kind: str = "lifecycle",
    ) -> HookRun:
        """Convert handler launch failures into auditable fail-open hook results."""
        try:
            return self._execute(
                hook, payload, cwd, execution_kind=execution_kind
            )
        except Exception as exc:  # noqa: BLE001 - a broken hook never breaks its host event
            encoded = json.dumps(
                payload, ensure_ascii=False, separators=(",", ":"), default=str
            ).encode("utf-8")[:MAX_HOOK_INPUT]
            error = f"{type(exc).__name__}: hook handler failed to launch"
            run = HookRun(
                hook_id=hook["id"],
                event=hook["event"],
                status="failed",
                duration_ms=0,
                exit_code=None,
                timed_out=False,
                output={},
                stdout="",
                stderr=error,
            )
            self._audit(
                hook, run, encoded, error.encode(), execution_kind=execution_kind
            )
            return run

    def _communicate_bounded(
        self,
        process: subprocess.Popen[bytes],
        input_bytes: bytes,
        *,
        timeout: float,
    ) -> tuple[bytes, bytes, bool, bool]:
        """Drain pipes concurrently and kill the process tree at the hard byte limit."""
        stdout_buffer = bytearray()
        stderr_buffer = bytearray()
        output_limited = threading.Event()

        def drain(stream: Any, buffer: bytearray) -> None:
            try:
                while True:
                    chunk = stream.read(64 * 1024)
                    if not chunk:
                        return
                    remaining = MAX_HOOK_OUTPUT - len(buffer)
                    if remaining > 0:
                        buffer.extend(chunk[:remaining])
                    if len(chunk) > remaining:
                        output_limited.set()
                        self._terminate_tree(process)
                        return
            except (OSError, ValueError):
                return

        def write_input() -> None:
            assert process.stdin is not None
            try:
                process.stdin.write(input_bytes)
                process.stdin.flush()
            except (BrokenPipeError, OSError, ValueError):
                pass
            finally:
                try:
                    process.stdin.close()
                except (OSError, ValueError):
                    pass

        assert process.stdout is not None
        assert process.stderr is not None
        workers = [
            threading.Thread(target=drain, args=(process.stdout, stdout_buffer), daemon=True),
            threading.Thread(target=drain, args=(process.stderr, stderr_buffer), daemon=True),
            threading.Thread(target=write_input, daemon=True),
        ]
        for worker in workers:
            worker.start()
        timed_out = False
        try:
            process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            self._terminate_tree(process)
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=10)
        for worker in workers:
            worker.join(timeout=10)
        return (
            bytes(stdout_buffer),
            bytes(stderr_buffer),
            timed_out,
            output_limited.is_set(),
        )

    def _environment(self, hook: dict[str, Any]) -> dict[str, str]:
        allowed = {
            "path", "pathext", "systemroot", "windir", "comspec", "tmp", "temp",
            "home", "userprofile", "appdata", "localappdata", "lang", "lc_all",
        }
        environment = {
            key: value for key, value in os.environ.items() if key.casefold() in allowed
        }
        if hook.get("source_kind") == "plugin":
            plugin_root = hook["plugin_root"]
            plugin_data = str((self.data_root / hook["plugin_id"]).resolve())
            Path(plugin_data).mkdir(parents=True, exist_ok=True)
            environment.update(
                {
                    "PLUGIN_ROOT": plugin_root,
                    "PLUGIN_DATA": plugin_data,
                    "CLAUDE_PLUGIN_ROOT": plugin_root,
                    "CLAUDE_PLUGIN_DATA": plugin_data,
                }
            )
        return environment

    @staticmethod
    def _terminate_tree(process: subprocess.Popen[bytes]) -> None:
        if process.poll() is not None:
            return
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                capture_output=True, check=False, shell=False, timeout=10,
            )
        else:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

    def _audit(
        self,
        hook: dict[str, Any],
        run: HookRun,
        input_bytes: bytes,
        output_bytes: bytes,
        *,
        execution_kind: str = "lifecycle",
    ) -> None:
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO hook_events (event_id, hook_id, plugin_id, "
                "definition_hash, hook_event, outcome, duration_ms, exit_code, "
                "timed_out, input_sha256, output_sha256, created_at, execution_kind) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    uuid4().hex, hook["id"], hook["plugin_id"], hook["definition_hash"],
                    hook["event"], run.status, run.duration_ms, run.exit_code,
                    int(run.timed_out), hashlib.sha256(input_bytes).hexdigest(),
                    hashlib.sha256(output_bytes).hexdigest(), self._now(), execution_kind,
                ),
            )

    def _config_definitions(
        self,
        root: Path,
        kind: str,
        *,
        explicit_path: Path | None = None,
    ) -> list[dict[str, Any]]:
        layer = self._layer_identity(root, kind, explicit_path=explicit_path)
        if not layer["present"]:
            return []
        sources: list[tuple[str, dict[str, Any]]] = []
        errors: list[str] = []
        paths = [explicit_path] if explicit_path is not None else [
            root / "hooks.json", root / "config.toml"
        ]
        for path in paths:
            if path is None or not path.is_file():
                continue
            try:
                if path.suffix.casefold() == ".toml":
                    payload = self._read_toml(path)
                    hooks = payload.get("hooks")
                    if hooks is None:
                        continue
                    sources.append((f"{path}#hooks", {"hooks": hooks}))
                else:
                    sources.append((str(path), self._read_json(path)))
            except (OSError, ValueError, json.JSONDecodeError, PluginError) as exc:
                errors.append(f"{path.name}: {exc}")
        if errors:
            return [
                {
                    "id": f"invalid:{layer['id']}",
                    "plugin_id": layer["id"],
                    "plugin_name": layer["label"],
                    "event": "Invalid",
                    "source": str(explicit_path or root),
                    "definition_hash": "",
                    "trust_status": "invalid",
                    "effective_enabled": False,
                    "load_error": "; ".join(errors)[:500],
                    "source_kind": kind,
                    "managed": kind == "managed",
                    "layer_warning": None,
                }
            ]
        owner = {
            "id": layer["id"],
            "name": layer["label"],
            "version": "config",
            "fingerprint": layer["fingerprint"],
            "layer_explicit_path": str(explicit_path) if explicit_path else None,
        }
        definitions = self._definitions_from_sources(owner, root, sources)
        layer_status = "trusted"
        if kind == "project":
            trusted_layer = self._layer_trusted_fingerprint(layer["id"])
            layer_status = (
                "trusted" if trusted_layer == layer["fingerprint"]
                else "modified" if trusted_layer else "review"
            )
        warning = (
            "hooks.json and inline config.toml hooks are both active and merged"
            if len(sources) > 1 else None
        )
        for definition in definitions:
            state = self._state(definition["id"])
            trusted_hash = state.get("trusted_definition_hash") if state else None
            managed = kind == "managed"
            supported = definition.get("handler_type") == "command"
            trust_status = "managed" if managed and supported else (
                "review" if supported else "unsupported"
            )
            if supported and not managed and trusted_hash:
                trust_status = (
                    "trusted" if trusted_hash == definition["definition_hash"]
                    else "modified"
                )
            enabled = supported and (
                True if managed else bool(state is None or state.get("enabled"))
            )
            definition.update(
                {
                    "plugin_name": layer["label"],
                    "plugin_version": "config",
                    "plugin_enabled": True,
                    "plugin_trust_status": layer_status,
                    "source_kind": kind,
                    "managed": managed,
                    "trust_status": trust_status,
                    "enabled": enabled,
                    "effective_enabled": bool(
                        enabled
                        and supported
                        and (managed or trust_status == "trusted")
                        and (kind != "project" or layer_status == "trusted")
                    ),
                    "layer_warning": warning,
                }
            )
        return definitions

    def _layer_identity(
        self,
        root: Path,
        kind: str,
        *,
        explicit_path: Path | None = None,
    ) -> dict[str, Any]:
        resolved = root.expanduser().resolve()
        paths = [explicit_path] if explicit_path is not None else [
            resolved / "hooks.json", resolved / "config.toml"
        ]
        digest = hashlib.sha256()
        present = False
        for path in paths:
            if path is None or not path.is_file():
                continue
            present = True
            if path.stat().st_size > MAX_COMPONENT_BYTES:
                digest.update(f"{path.name}:oversize".encode())
                continue
            digest.update(path.name.casefold().encode())
            digest.update(path.read_bytes())
        identity = f"{kind}\0{resolved}"
        return {
            "id": "hook_layer_" + hashlib.sha256(identity.encode()).hexdigest()[:24],
            "kind": kind,
            "label": {
                "user": "User Codex config",
                "project": "Project Codex config",
                "managed": "Managed Codex policy",
            }[kind],
            "root": str(resolved),
            "present": present,
            "fingerprint": digest.hexdigest() if present else "",
        }

    def _layer_trusted_fingerprint(self, layer_id: str) -> str | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT trusted_fingerprint FROM hook_layer_state WHERE layer_id=?",
                (layer_id,),
            ).fetchone()
        return None if row is None else row["trusted_fingerprint"]

    def _plugin_definitions(self, plugin: dict[str, Any]) -> list[dict[str, Any]]:
        root = Path(plugin["path"]).resolve()
        manifest = self._read_json(Path(plugin["manifest_path"]))
        declared = manifest.get("hooks", None)
        sources: list[tuple[str, dict[str, Any]]] = []
        if declared is None:
            default = root / "hooks" / "hooks.json"
            if default.is_file():
                sources.append((str(default), self._read_json(default)))
        else:
            entries = declared if isinstance(declared, list) else [declared]
            for index, entry in enumerate(entries[:50]):
                if isinstance(entry, str):
                    path = self._component_path(root, entry)
                    sources.append((str(path), self._read_json(path)))
                elif isinstance(entry, dict):
                    sources.append((f"{plugin['manifest_path']}#hooks[{index}]", entry))
                else:
                    raise PluginError("Plugin hooks entries must be paths or objects")
        return self._definitions_from_sources(plugin, root, sources)

    def _definitions_from_sources(
        self,
        owner: dict[str, Any],
        root: Path,
        sources: list[tuple[str, dict[str, Any]]],
    ) -> list[dict[str, Any]]:
        definitions = []
        for source, config in sources:
            mappings = config.get("hooks", config)
            if not isinstance(mappings, dict):
                raise PluginError("Hooks configuration requires a hooks object")
            for event, groups in mappings.items():
                if event not in HOOK_EVENTS or not isinstance(groups, list):
                    raise PluginError("Hook event is unsupported or malformed")
                for group_index, group in enumerate(groups[:100]):
                    if not isinstance(group, dict) or not isinstance(group.get("hooks"), list):
                        raise PluginError("Hook matcher group is malformed")
                    matcher = str(group.get("matcher") or "")
                    if len(matcher) > 500:
                        raise PluginError("Hook matcher exceeds safety limits")
                    try:
                        re.compile(matcher or "(?:)")
                    except re.error as exc:
                        raise PluginError("Hook matcher is not a valid regular expression") from exc
                    for handler_index, handler in enumerate(group["hooks"][:100]):
                        definitions.append(
                            self._definition(
                                owner, root, source, event, matcher, group_index,
                                handler_index, handler,
                            )
                        )
                        if len(definitions) >= MAX_HOOKS:
                            return definitions
        return definitions

    def _definition(
        self, plugin: dict[str, Any], root: Path, source: str, event: str,
        matcher: str, group_index: int, handler_index: int, value: Any,
    ) -> dict[str, Any]:
        if not isinstance(value, dict):
            raise PluginError("Hook handler must be an object")
        handler_type = str(value.get("type") or "")
        if handler_type not in {"command", "prompt", "agent"}:
            raise PluginError("Hook handler type is unsupported")
        if handler_type != "command":
            payload = str(value.get("prompt") or value.get("agent") or "")
            canonical = {
                "plugin_id": plugin["id"], "source": source, "event": event,
                "matcher": matcher, "type": handler_type, "payload": payload,
            }
            definition_hash = hashlib.sha256(
                json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode()
            ).hexdigest()
            identity = (
                f"{plugin['id']}\0{source}\0{event}\0{group_index}\0{handler_index}"
            )
            return {
                "id": "hook_" + hashlib.sha256(identity.encode()).hexdigest()[:32],
                "plugin_id": plugin["id"], "plugin_root": str(root), "event": event,
                "plugin_fingerprint": plugin["fingerprint"],
                "layer_explicit_path": plugin.get("layer_explicit_path"),
                "matcher": matcher, "source": source, "command": "",
                "command_windows": None, "timeout": 0.0, "async": False,
                "status_message": "", "additional_context_limit": 2500,
                "definition_hash": definition_hash, "load_error": None,
                "handler_type": handler_type,
                "skip_reason": "Handler parsed for compatibility but not executed",
            }
        command = str(value.get("command") or "")
        command_windows = str(value.get("commandWindows", value.get("command_windows")) or "")
        if not command or len(command) > MAX_COMMAND or len(command_windows) > MAX_COMMAND:
            raise PluginError("Hook command is missing or exceeds safety limits")
        timeout = float(value.get("timeout", 1 if event == "SessionEnd" else 600))
        maximum = 3.0 if event == "SessionEnd" else MAX_TIMEOUT
        if not 0 < timeout <= maximum:
            raise PluginError("Hook timeout exceeds the supported bound")
        asynchronous = bool(value.get("async", False)) and event != "SessionEnd"
        context_limit = int(value.get("additionalContextLimit", 2500))
        if not 1 <= context_limit <= 20_000:
            raise PluginError("Hook additional context limit is invalid")
        canonical = {
            "plugin_id": plugin["id"], "source": source, "event": event,
            "matcher": matcher, "type": "command", "command": command,
            "command_windows": command_windows, "timeout": timeout,
            "async": asynchronous, "additional_context_limit": context_limit,
        }
        definition_hash = hashlib.sha256(
            json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        identity = f"{plugin['id']}\0{source}\0{event}\0{group_index}\0{handler_index}"
        return {
            "id": "hook_" + hashlib.sha256(identity.encode()).hexdigest()[:32],
            "plugin_id": plugin["id"], "plugin_root": str(root), "event": event,
            "plugin_fingerprint": plugin["fingerprint"],
            "layer_explicit_path": plugin.get("layer_explicit_path"),
            "matcher": matcher, "source": source, "command": command,
            "command_windows": command_windows or None, "timeout": timeout,
            "async": asynchronous, "status_message": str(value.get("statusMessage") or "")[:200],
            "additional_context_limit": context_limit,
            "definition_hash": definition_hash, "load_error": None,
            "handler_type": "command", "skip_reason": None,
        }

    @staticmethod
    def _read_json(path: Path) -> dict[str, Any]:
        if not path.is_file() or path.stat().st_size > MAX_COMPONENT_BYTES:
            raise PluginError("Hook file is missing or exceeds safety limits")
        payload = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise PluginError("Hook file must contain an object")
        return payload

    @staticmethod
    def _read_toml(path: Path) -> dict[str, Any]:
        if not path.is_file() or path.stat().st_size > MAX_COMPONENT_BYTES:
            raise PluginError("Hook file is missing or exceeds safety limits")
        payload = tomllib.loads(path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise PluginError("Hook TOML must contain a table")
        return payload

    @staticmethod
    def _component_path(root: Path, value: str) -> Path:
        if not value.startswith("./"):
            raise PluginError("Plugin hook paths must start with ./")
        candidate = (root / value).resolve()
        if root not in candidate.parents or candidate.is_symlink():
            raise PluginError("Plugin hook path escapes plugin root")
        return candidate

    def _state(self, hook_id: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM hook_state WHERE hook_id=?", (hook_id,)
            ).fetchone()
        return None if row is None else dict(row)

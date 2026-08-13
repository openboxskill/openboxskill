"""Isolated MemPalace sidecar with a durable asynchronous outbox."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar
from uuid import uuid4

from core.safety.trust import redact_data, redact_text
from memory.memory import MemoryManager
from memory.qdrant_knowledge import build_qdrant_knowledge_index

if TYPE_CHECKING:
    from config.settings import Settings

logger = logging.getLogger(__name__)


def _subprocess_window_kwargs() -> dict[str, int]:
    """Prevent short-lived MemPalace subprocesses from flashing a console."""
    if sys.platform == "win32":
        return {"creationflags": subprocess.CREATE_NO_WINDOW}
    return {}


# ---------------------------------------------------------------------------
# Memory-worthiness filter
# ---------------------------------------------------------------------------
# Rule-based, zero-latency.  The goal is to keep *durable* knowledge
# (decisions, preferences, project facts, personal context) and drop
# *ephemeral* noise (news queries, weather, acknowledgments, filler).

# User inputs that are pure acknowledgments / filler – never worth archiving.
_ACK_PATTERN = re.compile(
    r"^[\s\W]*("
    r"好的?|ok|okay|嗯+|哦+|行|可以|谢谢|thanks?|thx|收到|明白|了解|知道了|"
    r"没问题|对|是的?|yeah|yep|sure|fine|cool|nice|👍|🙏|❤️|"
    r"哈哈+|呵呵|嗯嗯|好嘞|得嘞|中|中嘞|要得|可以可以|"
    r"我去|卧槽|牛逼|6+|厉害|绝了|笑死|"
    r"继续|接着|然后呢|还有呢|next"
    r")[\s\W。！!？?，,]*$",
    re.IGNORECASE,
)

# Topics that are inherently transient – the answer is useless after a day.
_EPHEMERAL_KEYWORDS = re.compile(
    r"(今天|今日|现在|当前|最新|实时).{0,6}(新闻|天气|气温|温度|汇率|股价|行情|比分|赛果)"
    r"|(新闻|天气|气温|温度|汇率|股价|行情|比分|赛果).{0,6}(怎么样|如何|多少|几度|啥情况)"
    r"|^(帮我?|给我|查一下|搜一下|看看).{0,10}(新闻|天气|气温|温度|汇率|股价|行情)"
    r"|合肥.{0,6}(新闻|天气|气温|温度)"
    r"|what.{0,6}(news|weather|temperature|score)",
    re.IGNORECASE,
)

# Minimum combined length (user + agent) to be considered substantive.
_MIN_COMBINED_CHARS = 80


def _is_worth_archiving(user_input: str, agent_content: str) -> bool:
    """Return True only if this turn contains durable knowledge worth mining."""
    user_stripped = user_input.strip()
    agent_stripped = agent_content.strip()

    # 1. Pure acknowledgment / filler from the user → skip.
    if _ACK_PATTERN.match(user_stripped):
        return False

    # 2. Ephemeral information query → skip.
    if _EPHEMERAL_KEYWORDS.search(user_stripped):
        return False

    # 3. Too short to carry any lasting value → skip.
    if len(user_stripped) + len(agent_stripped) < _MIN_COMBINED_CHARS:
        return False

    # 4. If the agent response is essentially empty or a pure status blob → skip.
    return bool(agent_stripped and agent_stripped not in ("{}", "null", "None"))


class EraseUnsupportedError(RuntimeError):
    """The sidecar backend verifiably lacks physical deletion support."""


class MemPalaceMemory:
    """Archive turns asynchronously and retrieve through the MemoryStack."""

    def __init__(
        self,
        *,
        wing: str,
        inbox_dir: str | Path = "memory/mempalace_inbox",
        outbox_dir: str | Path | None = None,
        palace_path: str | Path | None = None,
        python_executable: str | Path | None = None,
        command: str = "mempalace",
        background_ingest: bool = True,
        timeout_seconds: int = 120,
        wake_up_max_characters: int = 4_000,
        erasure_dir: str | Path | None = None,
    ) -> None:
        if not wing.strip():
            raise ValueError("MemPalace wing must not be empty")
        self.wing = wing.strip()
        self.inbox_dir = Path(inbox_dir)
        self.outbox_dir = Path(outbox_dir or self.inbox_dir / ".outbox")
        self.inbox_dir.mkdir(parents=True, exist_ok=True)
        self.outbox_dir.mkdir(parents=True, exist_ok=True)
        self.palace_path = str(palace_path) if palace_path else None
        self.python_executable = str(python_executable) if python_executable else None
        self.command = command
        self.background_ingest = background_ingest
        self.timeout_seconds = timeout_seconds
        self.wake_up_max_characters = wake_up_max_characters
        self._worker_lock = threading.Lock()
        self._drain_lock = threading.Lock()
        self._worker: threading.Thread | None = None
        self._closing = threading.Event()
        self._wake_up_cache: str | None = None
        self.erasure_dir = (
            Path(erasure_dir)
            if erasure_dir
            else self.outbox_dir.parent / "mempalace_erasure"
        )
        self.erasure_dir.mkdir(parents=True, exist_ok=True)
        self._erasure_drain_lock = threading.Lock()
        self._capabilities_cache: dict[str, Any] | None = None

    @staticmethod
    def is_available() -> bool:
        """Return whether MemPalace is importable in the current process."""
        return importlib.util.find_spec("mempalace") is not None

    def sidecar_available(self) -> bool:
        """Check either the configured bridge interpreter or local package."""
        if self.python_executable:
            return Path(self.python_executable).is_file() or shutil.which(
                self.python_executable
            ) is not None
        return self.is_available()

    def search(
        self,
        query: str,
        limit: int = 5,
        namespace: str | None = None,
    ) -> list[dict[str, Any]]:
        """Search global plus the requested project wing without cross-project reads."""
        project_id = (
            namespace.removeprefix("project:")
            if namespace and namespace.startswith("project:")
            else None
        )
        wings = [self.wing]
        if project_id:
            wings.append(self._project_wing(project_id))
        memories: list[dict[str, Any]] = []
        errors = []
        for wing in wings:
            try:
                items = self._search_wing(query, wing=wing, limit=limit)
            except Exception as exc:  # noqa: BLE001 - one wing must not hide another
                errors.append(exc)
                continue
            scope = "project" if wing != self.wing else "global"
            for item in items:
                item.setdefault("scope", scope)
                item.setdefault("project_id", project_id if scope == "project" else None)
                item.setdefault("requested_by", namespace)
                memories.append(item)
        if not memories and len(errors) == len(wings) and errors:
            raise errors[0]
        return memories[:limit]

    def _search_wing(self, query: str, *, wing: str, limit: int) -> list[dict[str, Any]]:
        """Run one L3 search; topical rooms remain mining-owned."""
        # Conversation mining assigns topical rooms. Agent names are caller
        # provenance, not valid room names, so do not incorrectly filter them.
        room = None
        if self.python_executable:
            result = self._bridge(
                "search",
                query=query,
                wing=wing,
                room=room,
                limit=limit,
            )
        else:
            if not self.is_available():
                raise RuntimeError("MemPalace sidecar is not configured")
            from mempalace.config import MempalaceConfig
            from mempalace.searcher import search_memories

            palace_path = self.palace_path or str(MempalaceConfig().palace_path)
            response = search_memories(
                query=query,
                palace_path=palace_path,
                wing=wing,
                room=room,
                n_results=limit,
            )
            if error := response.get("error"):
                raise RuntimeError(f"MemPalace search failed: {error}")
            result = response.get("results", [])
        memories = redact_data(
            result if isinstance(result, list) else [{"text": str(result)}]
        )
        for item in memories:
            item.setdefault("wing", wing)
            item.setdefault("room", room)
            item.setdefault("layer", "L3")
        return memories[:limit]

    def _project_wing(self, project_id: str) -> str:
        safe_id = "".join(character for character in project_id if character.isalnum())[:32]
        if not safe_id:
            raise ValueError("Project memory namespace is invalid")
        return f"{self.wing}-project-{safe_id}"

    def wake_up(self) -> str:
        """Load and cache bounded L0/L1 identity and essential-story context."""
        if self.wake_up_max_characters == 0:
            return ""
        if self._wake_up_cache is None:
            if self.python_executable:
                value = self._bridge("wake_up", wing=self.wing)
            else:
                if not self.is_available():
                    raise RuntimeError("MemPalace sidecar is not configured")
                from mempalace.layers import MemoryStack

                value = MemoryStack(palace_path=self.palace_path).wake_up(wing=self.wing)
            self._wake_up_cache = redact_text(str(value))[
                : self.wake_up_max_characters
            ]
        return self._wake_up_cache

    def archive(
        self,
        user_input: str,
        agent: str,
        result: dict[str, Any],
        metadata: dict[str, Any] | None = None,
    ) -> None:
        """Atomically enqueue a verbatim turn for background mining.

        Two layers of filtering:
        1. Strip system-only fields; skip if nothing substantive remains.
        2. Apply a memory-worthiness gate: acknowledgments, ephemeral
           queries, and trivially short exchanges are dropped.
        """
        # --- Layer 1: strip system metadata --------------------------------
        _SYSTEM_FIELDS = {
            "route_reason",
            "context_stats",
            "execution_plan",
            "iterations",
            "error",
            "retry",
        }
        filtered_result = redact_data({
            key: value for key, value in result.copy().items()
            if key not in _SYSTEM_FIELDS
        })
        safe_user_input = redact_text(user_input)
        if not filtered_result or set(filtered_result) == {"status"}:
            return

        agent_text = next(
            (
                filtered_result[key]
                for key in ("response", "content", "reply")
                if isinstance(filtered_result.get(key), str)
            ),
            None,
        )
        agent_content = (
            agent_text
            if agent_text is not None
            else json.dumps(filtered_result, ensure_ascii=False, indent=2)
        )

        # --- Layer 2: memory-worthiness gate -------------------------------
        if not _is_worth_archiving(safe_user_input, agent_content):
            logger.debug(
                "Skipping archive for agent=%s (not worth remembering)", agent,
            )
            return

        # --- Write inbox transcript + outbox event -------------------------
        timestamp = datetime.now(UTC)
        safe_metadata = redact_data(dict(metadata or {}))
        project_id = str(safe_metadata.get("project_id") or "")
        wing = self._project_wing(project_id) if project_id else self.wing
        event_id = f"{timestamp.strftime('%Y%m%dT%H%M%S%fZ')}-{uuid4().hex[:8]}"
        transcript = self.inbox_dir / f"{event_id}-{agent}.md"
        transcript.write_text(
            (
                "# Bigbox Agent conversation\n"
                f"- event_id: {event_id}\n"
                f"- timestamp: {timestamp.isoformat()}\n"
                f"- wing: {wing}\n"
                f"- agent: {agent}\n"
                f"- memory_id: {safe_metadata.get('memory_id', '')}\n"
                f"- scope: {safe_metadata.get('scope', 'global')}\n"
                f"- project_id: {project_id}\n"
                f"## User\n{safe_user_input}\n"
                "## Agent\n"
                f"{agent_content}\n"
            ),
            encoding="utf-8",
        )
        event = {
            "id": event_id,
            "status": "pending",
            "created_at": timestamp.isoformat(),
            "updated_at": timestamp.isoformat(),
            "attempts": 0,
            "agent": agent,
            "wing": wing,
            "memory_id": safe_metadata.get("memory_id"),
            "scope": safe_metadata.get("scope", "global"),
            "project_id": project_id or None,
            "source_dir": str(self.inbox_dir.resolve()),
            "source_file": str(transcript.resolve()),
            "error": None,
        }
        self._write_event(event)
        if self.background_ingest:
            self._schedule_drain()

    def drain_outbox(self, limit: int | None = None) -> dict[str, int]:
        """Mine pending events synchronously; safe to call after a crash."""
        with self._drain_lock:
            return self._drain_outbox_locked(limit)

    def _drain_outbox_locked(self, limit: int | None = None) -> dict[str, int]:
        counts = {"completed": 0, "failed": 0}
        processed = 0
        for path in sorted(self.outbox_dir.glob("*.json")):
            if limit is not None and processed >= limit:
                break
            event = json.loads(path.read_text(encoding="utf-8"))
            if event.get("status") == "completed":
                continue
            processed += 1
            event["status"] = "processing"
            event["attempts"] = int(event.get("attempts", 0)) + 1
            event["updated_at"] = datetime.now(UTC).isoformat()
            self._write_event(event)
            try:
                self._mine_event(event)
            except Exception as exc:
                event["status"] = "failed"
                event["error"] = redact_text(f"{type(exc).__name__}: {exc}")
                counts["failed"] += 1
                logger.exception("MemPalace mining failed for event %s", event["id"])
            else:
                event["status"] = "completed"
                event["error"] = None
                counts["completed"] += 1
                self._wake_up_cache = None
            event["updated_at"] = datetime.now(UTC).isoformat()
            self._write_event(event)
        return counts

    def diagnostics(self) -> dict[str, Any]:
        """Return sidecar availability and durable queue counts."""
        counts = {"pending": 0, "processing": 0, "failed": 0, "completed": 0}
        latest_sync: str | None = None
        latest_error: str | None = None
        latest_error_at: str | None = None
        for path in self.outbox_dir.glob("*.json"):
            try:
                event = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            status = event.get("status", "failed")
            counts[status] = counts.get(status, 0) + 1
            if status == "completed":
                latest_sync = max(latest_sync or "", event.get("updated_at", "")) or None
            if status == "failed" and event.get("updated_at", "") >= (latest_error_at or ""):
                latest_error = event.get("error")
                latest_error_at = event.get("updated_at")
        available = self.sidecar_available()
        worker_running = self._worker is not None and self._worker.is_alive()
        return {
            "backend": "mempalace",
            "status": "ready" if available and not counts["failed"] else (
                "degraded" if available else "unavailable"
            ),
            "available": available,
            "queue": counts,
            "last_synced_at": latest_sync,
            "last_error": latest_error,
            "last_error_at": latest_error_at,
            "worker": {
                "running": worker_running,
                "closing": self._closing.is_set(),
            },
            "wing": self.wing,
        }

    # ------------------------------------------------------------------
    # Physical erasure: capability probe, erase outbox, and receipts
    # ------------------------------------------------------------------
    _ERASURE_MAX_ATTEMPTS: ClassVar[int] = 5
    _ERASURE_STATUS_MAP: ClassVar[dict[str, str]] = {
        "pending": "erase_pending",
        "processing": "erase_processing",
        "failed": "erase_failed",
        "completed": "erased",
        "unavailable": "erase_unavailable",
        "cancelled": "recall_suppressed_not_physically_erased",
    }

    def capabilities(self, *, force: bool = False) -> dict[str, Any]:
        """Probe sidecar deletion support; unavailable is never cached."""
        if self._capabilities_cache is not None and not force:
            return dict(self._capabilities_cache)
        if not self.sidecar_available():
            result: dict[str, Any] = {
                "status": "unavailable",
                "reason": "sidecar_not_configured",
            }
        else:
            try:
                probed = self._run_bridge_op("capabilities")
            except Exception as exc:
                logger.exception("MemPalace capability probe failed")
                result = {
                    "status": "unavailable",
                    "reason": f"{type(exc).__name__}: {exc}",
                }
            else:
                result = dict(probed or {})
                result.setdefault("status", "unavailable")
        if result.get("status") != "unavailable":
            self._capabilities_cache = result
        return dict(result)

    def enqueue_erasure(
        self,
        memory_id: str,
        *,
        scope: str = "global",
        project_id: str | None = None,
    ) -> dict[str, Any]:
        """Durably queue a physical sidecar erase for one stable memory ID."""
        memory_id = str(memory_id)
        event_id = f"erase-{hashlib.sha256(memory_id.encode()).hexdigest()[:20]}"
        existing = self._read_erasure_event(event_id)
        if existing is not None and existing.get("status") in {
            "pending",
            "processing",
            "failed",
            "unavailable",
        }:
            return existing
        timestamp = datetime.now(UTC).isoformat()
        cycle = int((existing or {}).get("cycle", 0)) + 1
        event = {
            "id": event_id,
            "kind": "erase",
            "cycle": cycle,
            "status": "pending",
            "memory_id": memory_id,
            "idempotency_key": f"{memory_id}:{cycle}",
            "scope": scope or "global",
            "project_id": project_id,
            "source_files": self._transcripts_for(memory_id),
            "created_at": (existing or {}).get("created_at", timestamp),
            "updated_at": timestamp,
            "attempts": 0,
            "error": None,
            "receipt": None,
        }
        self._write_erasure_event(event)
        if self.background_ingest:
            self._schedule_drain()
        return event

    def drain_erasure(self, limit: int | None = None) -> dict[str, int]:
        """Process queued erasures; safe to call after a crash."""
        with self._erasure_drain_lock:
            counts = {"completed": 0, "failed": 0}
            processed = 0
            for path in sorted(self.erasure_dir.glob("*.json")):
                if limit is not None and processed >= limit:
                    break
                event = self._read_erasure_event(path.stem)
                if event is None:
                    continue
                status = event.get("status")
                if status in {"completed", "cancelled", "unavailable"}:
                    continue
                if int(event.get("attempts", 0)) >= self._ERASURE_MAX_ATTEMPTS:
                    continue
                processed += 1
                event["status"] = "processing"
                event["attempts"] = int(event.get("attempts", 0)) + 1
                event["updated_at"] = datetime.now(UTC).isoformat()
                self._write_erasure_event(event)
                try:
                    self._erase_event(event)
                except EraseUnsupportedError as exc:
                    event["status"] = "unavailable"
                    event["error"] = redact_text(str(exc))
                    counts["failed"] += 1
                except Exception as exc:
                    event["status"] = "failed"
                    event["error"] = redact_text(f"{type(exc).__name__}: {exc}")
                    counts["failed"] += 1
                    logger.exception("MemPalace erasure failed for %s", event["id"])
                else:
                    event["status"] = "completed"
                    event["error"] = None
                    counts["completed"] += 1
                event["updated_at"] = datetime.now(UTC).isoformat()
                self._write_erasure_event(event)
            return counts

    def erasure_event(self, memory_id: str) -> dict[str, Any] | None:
        """Return the durable erasure event for one memory, when present."""
        event_id = f"erase-{hashlib.sha256(str(memory_id).encode()).hexdigest()[:20]}"
        return self._read_erasure_event(event_id)

    def erasure_states(self) -> dict[str, str]:
        """Map memory IDs to their latest physical-erasure state."""
        states: dict[str, str] = {}
        for path in sorted(self.erasure_dir.glob("*.json")):
            event = self._read_erasure_event(path.stem)
            if event is None or not event.get("memory_id"):
                continue
            states[str(event["memory_id"])] = self._ERASURE_STATUS_MAP.get(
                str(event.get("status")), "erase_unknown"
            )
        return states

    def erasure_signature(self) -> tuple[int, int]:
        """Cheap change detector so catalogs notice erasure transitions."""
        count = 0
        latest = 0
        for path in self.erasure_dir.glob("*.json"):
            try:
                stat = path.stat()
            except OSError:
                continue
            count += 1
            latest = max(latest, stat.st_mtime_ns)
        return (count, latest)

    def cancel_erasure(self, memory_id: str) -> bool:
        """Cancel a not-yet-completed erasure; completed erasures stand."""
        event = self.erasure_event(memory_id)
        if event is None:
            return False
        if event.get("status") not in {"pending", "failed", "unavailable"}:
            return False
        event["status"] = "cancelled"
        event["updated_at"] = datetime.now(UTC).isoformat()
        self._write_erasure_event(event)
        return True

    def reingest(self, memory_id: str) -> bool:
        """Re-mine retained transcripts to rebuild an erased sidecar copy."""
        sources = self._transcripts_for(memory_id)
        if not sources:
            return False
        timestamp = datetime.now(UTC)
        created: list[str] = []
        for source in sources:
            frontmatter = self._transcript_frontmatter(Path(source))
            event_id = f"reingest-{timestamp.strftime('%Y%m%dT%H%M%S%fZ')}-{uuid4().hex[:8]}"
            event = {
                "id": event_id,
                "status": "pending",
                "created_at": timestamp.isoformat(),
                "updated_at": timestamp.isoformat(),
                "attempts": 0,
                "agent": frontmatter.get("agent", "bigbox"),
                "wing": frontmatter.get("wing", self.wing),
                "memory_id": str(memory_id),
                "scope": frontmatter.get("scope", "global"),
                "project_id": frontmatter.get("project_id") or None,
                "source_dir": str(Path(source).parent),
                "source_file": source,
                "error": None,
            }
            self._write_event(event)
            created.append(event_id)
        self.drain_outbox()
        for event_id in created:
            try:
                event = json.loads(
                    (self.outbox_dir / f"{event_id}.json").read_text(encoding="utf-8")
                )
            except (OSError, json.JSONDecodeError):
                return False
            if event.get("status") != "completed":
                return False
        return True

    def _run_bridge_op(self, operation: str, **values: Any) -> Any:
        """Run one bridge operation via subprocess or the embedded package."""
        if self.python_executable:
            return self._bridge(operation, **values)
        if not self.is_available():
            raise RuntimeError("MemPalace sidecar is not configured")
        from memory.mempalace_bridge import execute

        return execute(
            {"operation": operation, "palace_path": self.palace_path, **values}
        )

    def _erase_event(self, event: dict[str, Any]) -> None:
        capabilities = self.capabilities()
        status = capabilities.get("status")
        if status == "unsupported":
            raise EraseUnsupportedError(
                "MemPalace backend does not support physical deletion"
            )
        if status != "supported":
            raise RuntimeError(
                f"MemPalace capability probe unavailable: "
                f"{capabilities.get('reason', 'unknown')}"
            )
        memory_id = str(event["memory_id"])
        sources = sorted(
            set(event.get("source_files") or []) | set(self._transcripts_for(memory_id))
        )
        event["source_files"] = sources
        result = self._run_bridge_op(
            "erase",
            memory_id=memory_id,
            source_files=sources,
        )
        event["receipt"] = {
            "memory_id": memory_id,
            "scope": event.get("scope", "global"),
            "project_id": event.get("project_id"),
            "result_code": (result or {}).get("result_code"),
            "deleted": int((result or {}).get("deleted") or 0),
            "ids_digest": (result or {}).get("ids_digest"),
            "completed_at": datetime.now(UTC).isoformat(),
        }

    def _transcripts_for(self, memory_id: str) -> list[str]:
        """Locate verbatim inbox transcripts carrying one stable memory ID."""
        marker = f"- memory_id: {memory_id}"
        found: list[str] = []
        for path in sorted(self.inbox_dir.glob("*.md")):
            try:
                with path.open(encoding="utf-8", errors="replace") as stream:
                    head = stream.read(4096)
            except OSError:
                continue
            if marker in head:
                found.append(str(path.resolve()))
        for path in sorted(self.outbox_dir.glob("*.json")):
            try:
                event = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if str(event.get("memory_id") or "") != str(memory_id):
                continue
            source = event.get("source_file")
            if source:
                found.append(str(source))
        return list(dict.fromkeys(found))

    @staticmethod
    def _transcript_frontmatter(path: Path) -> dict[str, str]:
        fields: dict[str, str] = {}
        try:
            with path.open(encoding="utf-8", errors="replace") as stream:
                head = stream.read(4096)
        except OSError:
            return fields
        for line in head.splitlines():
            match = re.match(r"^- (wing|agent|scope|project_id):\s*(.*)$", line)
            if match:
                fields[match.group(1)] = match.group(2).strip()
        return fields

    def _erasure_pending(self) -> bool:
        for path in self.erasure_dir.glob("*.json"):
            event = self._read_erasure_event(path.stem)
            if event is None:
                continue
            if event.get("status") in {"pending", "processing"}:
                return True
            if event.get("status") == "failed" and int(
                event.get("attempts", 0)
            ) < self._ERASURE_MAX_ATTEMPTS:
                return True
        return False

    def _read_erasure_event(self, event_id: str) -> dict[str, Any] | None:
        try:
            event = json.loads(
                (self.erasure_dir / f"{event_id}.json").read_text(encoding="utf-8")
            )
        except (OSError, json.JSONDecodeError):
            return None
        return event if isinstance(event, dict) else None

    def _write_erasure_event(self, event: dict[str, Any]) -> None:
        path = self.erasure_dir / f"{event['id']}.json"
        temporary = path.with_suffix(".json.tmp")
        temporary.write_text(
            json.dumps(redact_data(event), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        temporary.replace(path)

    def start(self) -> None:
        """Resume pending, interrupted, and failed events after startup."""
        self._closing.clear()
        if not self.background_ingest:
            return
        queue = self.diagnostics()["queue"]
        if (
            queue["pending"]
            or queue["processing"]
            or queue["failed"]
            or self._erasure_pending()
        ):
            self._schedule_drain()

    def shutdown(self, timeout: float = 5.0) -> bool:
        """Stop accepting worker launches and wait for the active drain."""
        self._closing.set()
        with self._worker_lock:
            worker = self._worker
        if worker is None or not worker.is_alive():
            return True
        worker.join(timeout=max(0.0, timeout))
        return not worker.is_alive()

    def _bridge(self, operation: str, **values: Any) -> Any:
        request = {
            "operation": operation,
            "palace_path": self.palace_path,
            **values,
        }
        bridge = Path(__file__).with_name("mempalace_bridge.py")
        handle, request_name = tempfile.mkstemp(prefix="bigbox-memory-", suffix=".json")
        os.close(handle)
        request_path = Path(request_name)
        try:
            request_path.write_text(
                json.dumps(request, ensure_ascii=False),
                encoding="utf-8",
            )
            completed = subprocess.run(
                [self.python_executable or sys.executable, str(bridge), "--request", str(request_path)],
                check=False,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self.timeout_seconds,
                **_subprocess_window_kwargs(),
            )
            output = completed.stdout.strip().splitlines()
            if not output:
                raise RuntimeError(completed.stderr.strip() or "MemPalace bridge returned no data")
            response = json.loads(output[-1])
            if completed.returncode or not response.get("ok"):
                raise RuntimeError(response.get("error") or completed.stderr.strip())
            return response.get("result")
        finally:
            request_path.unlink(missing_ok=True)

    def _mine_event(self, event: dict[str, Any]) -> None:
        executable = shutil.which(self.command)
        if executable is None:
            raise RuntimeError(
                f"MemPalace CLI '{self.command}' is unavailable; install it with uv tool"
            )
        subprocess.run(
            [
                executable,
                "mine",
                event["source_dir"],
                "--mode",
                "convos",
                "--wing",
                event["wing"],
                "--agent",
                event["agent"],
            ],
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=self.timeout_seconds,
            **_subprocess_window_kwargs(),
        )

    def _schedule_drain(self) -> None:
        with self._worker_lock:
            if self._closing.is_set():
                return
            if self._worker is not None and self._worker.is_alive():
                return
            self._worker = threading.Thread(
                target=self._background_drain,
                name="bigbox-mempalace-outbox",
                daemon=True,
            )
            self._worker.start()

    def _background_drain(self) -> None:
        """Drain events created while the worker was already active."""
        while True:
            self.drain_outbox()
            self.drain_erasure()
            queue = self.diagnostics()["queue"]
            if (
                not queue["pending"]
                and not queue["processing"]
                and not self._erasure_pending()
            ):
                return

    def _write_event(self, event: dict[str, Any]) -> None:
        path = self.outbox_dir / f"{event['id']}.json"
        temporary = path.with_suffix(".json.tmp")
        temporary.write_text(
            json.dumps(redact_data(event), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        temporary.replace(path)


def build_memory_manager(settings: Settings) -> MemoryManager:
    """Select an isolated MemPalace sidecar or safe local fallback."""
    conventional_python = Path(".mempalace-venv") / "Scripts" / "python.exe"
    python_executable = settings.mempalace_python
    uses_default_memory = Path(settings.bigbox_memory_dir) == Path("memory/data")
    if (
        python_executable is None
        and uses_default_memory
        and conventional_python.is_file()
    ):
        python_executable = conventional_python.resolve()
    configured_bridge = bool(python_executable)
    embedded_available = MemPalaceMemory.is_available()
    use_mempalace = settings.memory_backend == "mempalace" or (
        settings.memory_backend == "auto" and (configured_bridge or embedded_available)
    )
    vector_memory = None
    if use_mempalace:
        command = settings.mempalace_command
        conventional_command = (
            Path(python_executable).with_name("mempalace.exe")
            if python_executable
            else None
        )
        if (
            command == "mempalace"
            and conventional_command is not None
            and conventional_command.is_file()
        ):
            command = str(conventional_command)
        vector_memory = MemPalaceMemory(
            wing=settings.mempalace_wing,
            inbox_dir=settings.bigbox_memory_dir.parent / "mempalace_inbox",
            outbox_dir=settings.bigbox_memory_dir.parent / "mempalace_outbox",
            palace_path=settings.mempalace_palace_path,
            python_executable=python_executable,
            command=command,
            background_ingest=settings.mempalace_background_ingest,
            timeout_seconds=settings.mempalace_timeout_seconds,
            wake_up_max_characters=settings.mempalace_wake_up_max_characters,
        )
    knowledge_index = (
        build_qdrant_knowledge_index(settings)
        if settings.knowledge_vector_enabled
        else None
    )
    from core.project_identities import ProjectIdentityStore

    identity_store = ProjectIdentityStore(
        Path(settings.bigbox_memory_dir) / "project_identities.sqlite"
    )
    return MemoryManager(
        settings.bigbox_memory_dir,
        vector_memory=vector_memory,
        knowledge_index=knowledge_index,
        identity_store=identity_store,
    )

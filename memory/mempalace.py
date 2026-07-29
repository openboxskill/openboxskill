"""Isolated MemPalace sidecar with a durable asynchronous outbox."""

from __future__ import annotations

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
from typing import TYPE_CHECKING, Any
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
        """Run scoped L3 semantic search and preserve result provenance."""
        wing = self.wing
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
            item.setdefault("requested_by", namespace)
        return memories[:limit]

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
        event_id = f"{timestamp.strftime('%Y%m%dT%H%M%S%fZ')}-{uuid4().hex[:8]}"
        transcript = self.inbox_dir / f"{event_id}-{agent}.md"
        transcript.write_text(
            (
                "# Bigbox Agent conversation\n"
                f"- event_id: {event_id}\n"
                f"- timestamp: {timestamp.isoformat()}\n"
                f"- wing: {self.wing}\n"
                f"- agent: {agent}\n"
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
            "wing": self.wing,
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

    def start(self) -> None:
        """Resume pending, interrupted, and failed events after startup."""
        self._closing.clear()
        if not self.background_ingest:
            return
        queue = self.diagnostics()["queue"]
        if queue["pending"] or queue["processing"] or queue["failed"]:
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
            queue = self.diagnostics()["queue"]
            if not queue["pending"] and not queue["processing"]:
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
    return MemoryManager(
        settings.bigbox_memory_dir,
        vector_memory=vector_memory,
        knowledge_index=knowledge_index,
    )

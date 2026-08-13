"""Local memory APIs with an extension seam for Qdrant vector memory."""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock
from typing import TYPE_CHECKING, Any, Protocol
from uuid import uuid4

from core.safety.trust import redact_data, redact_text
from memory.knowledge_index import KnowledgeIndex, knowledge_doc_id
from memory.profile_store import ProfileSnapshot, ProfileStore

if TYPE_CHECKING:
    from core.project_identities import ProjectIdentityStore

logger = logging.getLogger(__name__)


def project_memory_scope(
    project_context: dict[str, Any] | None,
    identity_store: ProjectIdentityStore | None = None,
) -> dict[str, str | None]:
    """Return a stable project namespace, preferring a worktree's source project.

    With an identity store, new memories use the credential-free portable key
    (normalized Git origin hash) so the scope survives cross-device moves; the
    legacy local path hash stays readable through scope-alias mapping.
    """
    context = project_context or {}
    raw_path = context.get("source_project_path") or context.get("project_path")
    if not raw_path:
        return {"scope": "global", "project_id": None, "project_path": None}
    path = Path(str(raw_path)).expanduser().resolve()
    normalized = str(path).replace("\\", "/").casefold()
    project_id = hashlib.sha256(normalized.encode()).hexdigest()[:20]
    result: dict[str, str | None] = {
        "scope": "project",
        "project_id": project_id,
        "project_path": str(path),
    }
    if identity_store is not None:
        portable = identity_store.portable_key_for(path)
        if portable:
            result["project_id"] = portable
            result["path_project_id"] = project_id
    return result

# ---------------------------------------------------------------------------
# Conversation-record hygiene
# ---------------------------------------------------------------------------
# System fields that are routing / execution metadata, not conversation
# content.  They bloat the audit log and pollute context retrieval.
_SYSTEM_FIELDS = frozenset({
    "route_reason",
    "context_stats",
    "execution_plan",
    "iterations",
    "error",
    "retry",
    "memory_hits",
})

# User inputs that are pure filler / test probes – not worth recording.
_FILLER_PATTERN = re.compile(
    r"^[\s\W]*("
    r"好的?|ok|okay|嗯+|哦+|行|可以|谢谢|thanks?|thx|收到|明白|了解|知道了|"
    r"没问题|对|是的?|yeah|yep|sure|fine|cool|nice|👍|🙏|❤️|"
    r"哈哈+|呵呵|嗯嗯|好嘞|得嘞|中|中嘞|要得|可以可以|"
    r"我去|卧槽|牛逼|6+|厉害|绝了|笑死|"
    r"继续|接着|然后呢|还有呢|next"
    r")[\s\W。！!？?，,]*$",
    re.IGNORECASE,
)

# Ephemeral queries whose answers expire within a day.
_EPHEMERAL_PATTERN = re.compile(
    r"(今天|今日|现在|当前|最新|实时).{0,6}(新闻|天气|气温|温度|汇率|股价|行情|比分|赛果)"
    r"|(新闻|天气|气温|温度|汇率|股价|行情|比分|赛果).{0,6}(怎么样|如何|多少|几度|啥情况)"
    r"|^(帮我?|给我|查一下|搜一下|看看).{0,10}(新闻|天气|气温|温度|汇率|股价|行情)"
    r"|合肥.{0,6}(新闻|天气|气温|温度)"
    r"|what.{0,6}(news|weather|temperature|score)",
    re.IGNORECASE,
)

# Test / smoke-test probes that should never enter the audit log.
_TEST_PROBE_PATTERN = re.compile(
    r"(smoke.?test|速度测试|只回复[：:]|验证码|能力检查|memory-smoke|qwen-fallback)"
    r"|^\?{2,}",
    re.IGNORECASE,
)

_MIN_COMBINED_CHARS = 60


def _is_worth_recording(user_input: str, result: dict[str, Any]) -> bool:
    """Decide whether a conversation turn deserves a place in the audit log."""
    user_stripped = user_input.strip()

    if _FILLER_PATTERN.match(user_stripped):
        return False
    if _EPHEMERAL_PATTERN.search(user_stripped):
        return False
    if _TEST_PROBE_PATTERN.search(user_stripped):
        return False

    # Extract the agent's textual reply for length check.
    agent_text = next(
        (result[k] for k in ("response", "content", "reply", "result")
         if isinstance(result.get(k), str)),
        "",
    )
    return len(user_stripped) + len(agent_text) >= _MIN_COMBINED_CHARS


class VectorMemory(Protocol):
    """Interface to implement with Qdrant in a later phase."""

    def add(self, text: str, metadata: dict[str, Any] | None = None) -> str:
        """Store an embedded memory and return its identifier."""

    def search(
        self,
        query: str,
        limit: int = 5,
        namespace: str | None = None,
    ) -> list[dict[str, Any]]:
        """Return semantically relevant memories."""

    def archive(
        self,
        user_input: str,
        agent: str,
        result: dict[str, Any],
        metadata: dict[str, Any] | None = None,
    ) -> None:
        """Archive verbatim conversation content for future indexing."""

    def wake_up(self) -> str:
        """Return bounded identity and essential-story context."""

    def diagnostics(self) -> dict[str, Any]:
        """Return sidecar health and ingestion state."""

    def start(self) -> None:
        """Recover durable work when the application starts."""

    def shutdown(self, timeout: float = 5.0) -> bool:
        """Wait briefly for background work during application shutdown."""


class MemoryRestoreError(RuntimeError):
    """Restore refused because the sidecar copy cannot be honestly rebuilt."""

    def __init__(self, message: str, *, code: str) -> None:
        super().__init__(message)
        self.code = code


class MemoryManager:
    """Manage profile, conversations, and plain-text knowledge locally."""

    def __init__(
        self,
        root: str | Path = "memory/data",
        vector_memory: VectorMemory | None = None,
        knowledge_index: KnowledgeIndex | None = None,
        identity_store: ProjectIdentityStore | None = None,
    ) -> None:
        self.root = Path(root)
        self.knowledge_dir = self.root.parent / "knowledge"
        self.root.mkdir(parents=True, exist_ok=True)
        self.knowledge_dir.mkdir(parents=True, exist_ok=True)
        self.profile_path = self.root / "user_profile.json"
        self.profile_store = ProfileStore(
            self.profile_path,
            self.root / "profile_events.jsonl",
        )
        self.conversation_path = self.root / "conversations.jsonl"
        self.memory_events_path = self.root / "memory_events.jsonl"
        self._conversation_lock = Lock()
        self._records_cache_signature: tuple[
            tuple[int, int], tuple[int, int], tuple[int, int] | None
        ] | None = None
        self._records_cache: list[dict[str, Any]] = []
        self.vector_memory = vector_memory
        self.knowledge_index = knowledge_index
        self.identity_store = identity_store

    def save_user_info(self, data: dict[str, Any]) -> dict[str, Any]:
        """Merge user profile fields into local JSON storage."""
        return self.profile_store.update_many(data).values

    def get_user_info(self) -> dict[str, Any]:
        """Load the user profile, returning an empty mapping when absent."""
        return self.profile_store.snapshot().values

    def profile_snapshot(self) -> ProfileSnapshot:
        """Return values plus optimistic-concurrency revision for management APIs."""
        return self.profile_store.snapshot()

    def add_conversation(
        self,
        user_input: str,
        task_type: str,
        agent: str,
        result: dict[str, Any],
        thread_id: str | None = None,
        project_context: dict[str, Any] | None = None,
    ) -> None:
        """Append a *clean* conversation record.

        Three hygiene layers run before anything hits disk:
        1. Strip system / routing metadata from the result dict.
        2. Apply a worthiness gate (filler, ephemeral, test probes, too-short).
        3. Redact obvious secrets (API keys, tokens) from all string values.
        """
        # --- Layer 1: strip system metadata --------------------------------
        clean_result = {
            k: v for k, v in result.items() if k not in _SYSTEM_FIELDS
        }
        if not clean_result or set(clean_result) <= {"status", "agent", "role", "task_type", "mode", "request"}:
            # Nothing but routing boilerplate – skip.
            return

        # --- Layer 2: worthiness gate --------------------------------------
        if not _is_worth_recording(user_input, clean_result):
            logger.debug("Skipping conversation record (not worth recording)")
            return

        # --- Layer 3: redact secrets ---------------------------------------
        clean_result = redact_data(clean_result)
        safe_input = redact_text(user_input)

        scope = project_memory_scope(
            project_context, identity_store=self.identity_store
        )
        if scope.get("path_project_id"):
            self._record_scope_alias(
                str(scope["path_project_id"]), str(scope["project_id"])
            )
        record = {
            "memory_id": f"mem_{uuid4().hex}",
            "timestamp": datetime.now(UTC).isoformat(),
            "thread_id": thread_id,
            "user_input": safe_input,
            "task_type": task_type,
            "agent": agent,
            "result": clean_result,
            **scope,
        }
        self._append_jsonl(self.conversation_path, record)
        if self.vector_memory is not None:
            try:
                metadata = {"memory_id": record["memory_id"], **scope}
                try:
                    self.vector_memory.archive(
                        safe_input,
                        agent,
                        clean_result,
                        metadata=metadata,
                    )
                except TypeError as exc:
                    if "metadata" not in str(exc):
                        raise
                    self.vector_memory.archive(safe_input, agent, clean_result)
            except Exception:
                logger.exception("MemPalace archive failed; local record was preserved")

    def get_conversations(self, limit: int = 20) -> list[dict[str, Any]]:
        """Return the most recent conversation records."""
        records = [item for item in self._conversation_records() if item["status"] == "active"]
        return records[-limit:]

    def list_memories(
        self,
        *,
        limit: int = 50,
        offset: int = 0,
        status: str = "active",
        project_id: str | None = None,
        query: str = "",
    ) -> dict[str, Any]:
        """List bounded authoritative memories with their latest management state."""
        if status not in {"active", "forgotten", "all"}:
            raise ValueError("Unsupported memory status")
        records = self._conversation_records()
        if status != "all":
            records = [item for item in records if item["status"] == status]
        if project_id:
            records = [item for item in records if item.get("project_id") == project_id]
        terms = self._search_terms(query) if query.strip() else []
        if terms:
            records = [
                item
                for item in records
                if all(term in self._memory_search_text(item) for term in terms)
            ]
        records.sort(key=lambda item: str(item.get("timestamp") or ""), reverse=True)
        total = len(records)
        bounded_limit = max(1, min(int(limit), 200))
        bounded_offset = max(0, int(offset))
        items = [self._memory_preview(item) for item in records[bounded_offset:]][
            :bounded_limit
        ]
        return {"items": items, "total": total, "limit": bounded_limit, "offset": bounded_offset}

    def get_memory(self, memory_id: str) -> dict[str, Any]:
        """Return one complete local memory record by stable ID."""
        for item in self._conversation_records():
            if item["memory_id"] == memory_id:
                return item
        raise KeyError(memory_id)

    def set_memory_status(
        self,
        memory_id: str,
        *,
        status: str,
        reason: str = "",
        actor: str = "user",
    ) -> dict[str, Any]:
        """Append a forget/restore event and return the newly effective record."""
        action = {"forgotten": "forget", "active": "restore"}.get(status)
        if action is None:
            raise ValueError("Unsupported memory status")
        current = self.get_memory(memory_id)
        if current["status"] == status:
            return current
        if status == "active":
            self._ensure_restorable(current)
        event = {
            "event_id": f"mev_{uuid4().hex}",
            "memory_id": memory_id,
            "action": action,
            "timestamp": datetime.now(UTC).isoformat(),
            "reason": redact_text(reason.strip())[:500],
            "actor": actor,
        }
        self._append_jsonl(self.memory_events_path, event)
        updated = self.get_memory(memory_id)
        if status == "forgotten":
            self._schedule_sidecar_erasure(updated)
        return updated

    def _ensure_restorable(self, current: dict[str, Any]) -> None:
        """Block restores that would fabricate sidecar state.

        A forgotten memory whose erasure is still queued can simply cancel the
        erasure. One that was already physically erased must be rebuilt through
        an explicit, verified re-ingest; otherwise restore is refused.
        """
        vector = self.vector_memory
        probe = getattr(vector, "erasure_event", None)
        if not callable(probe):
            return
        event = probe(current["memory_id"])
        if event is None:
            return
        erasure_status = event.get("status")
        if erasure_status in {"pending", "processing", "failed", "unavailable"}:
            cancel = getattr(vector, "cancel_erasure", None)
            if callable(cancel):
                cancel(current["memory_id"])
            return
        if erasure_status == "cancelled":
            return
        if erasure_status == "completed":
            reingest = getattr(vector, "reingest", None)
            if callable(reingest) and reingest(current["memory_id"]):
                return
            raise MemoryRestoreError(
                "侧车副本已物理擦除且无法重新 ingest，这条记忆不可恢复。",
                code="sidecar_erased_unrecoverable",
            )

    def _schedule_sidecar_erasure(self, record: dict[str, Any]) -> None:
        """Queue physical sidecar erasure without blocking the forget."""
        vector = self.vector_memory
        enqueue = getattr(vector, "enqueue_erasure", None)
        if not callable(enqueue):
            return
        try:
            enqueue(
                record["memory_id"],
                scope=str(record.get("scope") or "global"),
                project_id=record.get("project_id"),
            )
        except Exception:
            logger.exception(
                "Sidecar erasure enqueue failed; recall suppression remains"
            )

    def _sidecar_erasure_states(self) -> dict[str, str]:
        vector = self.vector_memory
        probe = getattr(vector, "erasure_states", None)
        if not callable(probe):
            return {}
        try:
            return probe()
        except Exception:
            logger.exception("Sidecar erasure states unavailable")
            return {}

    def _sidecar_erasure_signature(self) -> tuple[int, int] | None:
        vector = self.vector_memory
        probe = getattr(vector, "erasure_signature", None)
        if not callable(probe):
            return None
        try:
            return probe()
        except Exception:  # noqa: BLE001 - a broken probe must not break the catalog
            return None

    def _record_scope_alias(self, path_project_id: str, portable_key: str) -> None:
        """Persist a path-hash ↔ portable-key alias for compatible reads."""
        path = self.root / "project_scope_aliases.json"
        with self._conversation_lock:
            try:
                aliases = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                aliases = {}
            if aliases.get(path_project_id) == portable_key:
                return
            aliases[path_project_id] = portable_key
            temporary = path.with_suffix(".json.tmp")
            temporary.write_text(
                json.dumps(aliases, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            temporary.replace(path)

    def _scope_aliases(self) -> dict[str, str]:
        try:
            aliases = json.loads(
                (self.root / "project_scope_aliases.json").read_text(
                    encoding="utf-8"
                )
            )
        except (OSError, json.JSONDecodeError):
            return {}
        return {str(key): str(value) for key, value in aliases.items()}

    def _namespace_project_ids(self, namespace: str) -> set[str]:
        """All project IDs accepted for one namespace.

        Local alias entries cover memories this device wrote; cross-device
        portable keys are accepted only through an explicit identity binding
        whose local checkout resolves on this device.
        """
        requested = namespace.removeprefix("project:")
        ids = {requested}
        for path_id, portable in self._scope_aliases().items():
            if requested in {path_id, portable}:
                ids.update((path_id, portable))
        store = self.identity_store
        if store is not None:
            try:
                bindings = store.bindings()
            except Exception:
                logger.exception("Project identity bindings unavailable")
                bindings = []
            for binding in bindings:
                local_path = store.resolve(str(binding["local_project_id"]))
                if local_path is None:
                    continue
                normalized = str(local_path).replace("\\", "/").casefold()
                local_path_id = hashlib.sha256(normalized.encode()).hexdigest()[:20]
                portable = str(binding["portable_key"])
                if requested in {local_path_id, portable}:
                    ids.update((local_path_id, portable))
        return ids

    def _append_jsonl(self, path: Path, value: dict[str, Any]) -> None:
        payload = json.dumps(redact_data(value), ensure_ascii=False) + "\n"
        with self._conversation_lock, path.open("a", encoding="utf-8") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
            self._records_cache_signature = None

    def _conversation_records(self) -> list[dict[str, Any]]:
        signature = (
            self._file_signature(self.conversation_path),
            self._file_signature(self.memory_events_path),
            self._sidecar_erasure_signature(),
        )
        with self._conversation_lock:
            if signature == self._records_cache_signature:
                return [dict(item) for item in self._records_cache]
            events: dict[str, dict[str, Any]] = {}
            for event in self._read_jsonl(self.memory_events_path):
                memory_id = str(event.get("memory_id") or "")
                if memory_id and event.get("action") in {"forget", "restore"}:
                    events[memory_id] = event
            erasure_states = self._sidecar_erasure_states()
            records: list[dict[str, Any]] = []
            for raw in self._read_jsonl(self.conversation_path):
                item = dict(raw)
                memory_id = str(item.get("memory_id") or self._legacy_memory_id(item))
                item["memory_id"] = memory_id
                item.setdefault("scope", "global")
                item.setdefault("project_id", None)
                item.setdefault("project_path", None)
                event = events.get(memory_id)
                item["status"] = (
                    "forgotten" if event and event.get("action") == "forget" else "active"
                )
                item["latest_event"] = event
                item["sidecar_erasure"] = (
                    erasure_states.get(
                        memory_id, "recall_suppressed_not_physically_erased"
                    )
                    if item["status"] == "forgotten"
                    else None
                )
                records.append(item)
            self._records_cache_signature = signature
            self._records_cache = records
            return [dict(item) for item in records]

    @staticmethod
    def _file_signature(path: Path) -> tuple[int, int]:
        try:
            stat = path.stat()
        except FileNotFoundError:
            return (0, 0)
        return (stat.st_mtime_ns, stat.st_size)

    @staticmethod
    def _read_jsonl(path: Path) -> list[dict[str, Any]]:
        if not path.exists():
            return []
        records = []
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                value = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(value, dict):
                records.append(value)
        return records

    @staticmethod
    def _legacy_memory_id(record: dict[str, Any]) -> str:
        canonical = json.dumps(record, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return f"legacy_{hashlib.sha256(canonical.encode()).hexdigest()[:24]}"

    @staticmethod
    def _memory_search_text(item: dict[str, Any]) -> str:
        return json.dumps(
            {"user_input": item.get("user_input"), "result": item.get("result")},
            ensure_ascii=False,
        ).casefold()

    @classmethod
    def _memory_preview(cls, item: dict[str, Any]) -> dict[str, Any]:
        result = item.get("result") if isinstance(item.get("result"), dict) else {}
        answer = next(
            (
                str(result[key])
                for key in ("result", "response", "content", "reply")
                if result.get(key)
            ),
            "",
        )
        preview = f"{item.get('user_input', '')}\n{answer}".strip()
        return {
            key: item.get(key)
            for key in (
                "memory_id", "timestamp", "thread_id", "task_type", "agent", "scope",
                "project_id", "project_path", "status", "latest_event", "sidecar_erasure",
            )
        } | {"preview": preview[:500]}

    def add_knowledge(self, name: str, content: str) -> Path:
        """Store a UTF-8 Markdown knowledge file using a safe filename."""
        safe_name = Path(name).name
        if safe_name in {"", ".", ".."}:
            raise ValueError("Knowledge filename is invalid")
        path = self.knowledge_dir / safe_name
        safe_content = redact_text(content)
        path.write_text(safe_content, encoding="utf-8")
        if self.knowledge_index is not None:
            relative = path.relative_to(self.knowledge_dir).as_posix()
            try:
                register_path = getattr(
                    self.knowledge_index,
                    "set_document_path",
                    None,
                )
                if callable(register_path):
                    register_path(knowledge_doc_id(relative), relative)
                self.knowledge_index.index_document(
                    knowledge_doc_id(relative),
                    self._knowledge_title(safe_content, path.stem),
                    safe_content,
                )
            except Exception:
                logger.exception(
                    "Curated knowledge indexing failed; Markdown was preserved"
                )
        return path

    def delete_knowledge(self, name: str) -> bool:
        """Delete authoritative Markdown, then best-effort its derived index."""
        safe_name = Path(name).name
        if safe_name in {"", ".", ".."}:
            raise ValueError("Knowledge filename is invalid")
        path = self.knowledge_dir / safe_name
        if not path.is_file():
            return False
        relative = path.relative_to(self.knowledge_dir).as_posix()
        path.unlink()
        if self.knowledge_index is not None:
            try:
                self.knowledge_index.delete_document(
                    knowledge_doc_id(relative)
                )
            except Exception:
                logger.exception(
                    "Derived knowledge deletion failed; Markdown deletion remains authoritative"
                )
        return True

    def list_knowledge(self, *, limit: int = 100, query: str = "") -> dict[str, Any]:
        """List curated authoritative Markdown without exposing unbounded content."""
        terms = self._search_terms(query) if query.strip() else []
        items = []
        for path in sorted(
            self.knowledge_dir.glob("*.md"),
            key=lambda item: item.stat().st_mtime,
            reverse=True,
        ):
            content = path.read_text(encoding="utf-8", errors="replace")
            searchable = f"{path.name}\n{content}".casefold()
            if terms and not all(term in searchable for term in terms):
                continue
            items.append(
                {
                    "name": path.name,
                    "title": self._knowledge_title(content, path.stem),
                    "modified_at": datetime.fromtimestamp(
                        path.stat().st_mtime, UTC
                    ).isoformat(),
                    "size_bytes": path.stat().st_size,
                    "preview": content[:500],
                    "source": "curated_knowledge_markdown",
                }
            )
        bounded_limit = max(1, min(int(limit), 200))
        return {"items": items[:bounded_limit], "total": len(items), "limit": bounded_limit}

    def knowledge_diagnostics(self) -> dict[str, Any]:
        """Describe the optional curated index independently from memory."""
        if self.knowledge_index is None:
            return {"backend": "lexical", "status": "ready", "enabled": False}
        try:
            return {
                **self.knowledge_index.diagnostics(),
                "enabled": True,
            }
        except Exception as exc:
            logger.exception("Knowledge index diagnostics failed")
            return {
                "backend": "knowledge_index",
                "status": "degraded",
                "enabled": True,
                "error": type(exc).__name__,
            }

    @staticmethod
    def _search_terms(text: str) -> list[str]:
        """Tokenize mixed Chinese/English text without an external dependency."""
        normalized = text.casefold()
        latin = re.findall(r"[a-z0-9][a-z0-9_.-]*", normalized)
        chinese_runs = re.findall(r"[\u4e00-\u9fff]+", normalized)
        chinese: list[str] = []
        for run in chinese_runs:
            if len(run) <= 2:
                chinese.append(run)
                continue
            chinese.extend(run[index : index + 2] for index in range(len(run) - 1))
        return latin + chinese

    @staticmethod
    def _knowledge_title(content: str, fallback: str) -> str:
        for line in content.splitlines():
            if line.startswith("# "):
                return line[2:].strip() or fallback
        return fallback

    def _search_knowledge_lexical(
        self,
        query: str,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        """Rank curated Markdown recursively using phrase and lexical relevance.

        Semantic conversation recall remains a separate Context Engine layer.
        Keeping the sources separate prevents raw chat from being presented as
        curated project knowledge.
        """
        phrase = query.strip().casefold()
        query_terms = self._search_terms(query)
        if not phrase and not query_terms:
            return []

        documents: list[tuple[Path, str, str, Counter[str]]] = []
        document_frequency: Counter[str] = Counter()
        for path in sorted(self.knowledge_dir.rglob("*.md")):
            if not path.is_file():
                continue
            content = path.read_text(encoding="utf-8", errors="ignore")
            relative = path.relative_to(self.knowledge_dir).as_posix()
            searchable = f"{relative}\n{content}".casefold()
            term_counts = Counter(self._search_terms(searchable))
            documents.append((path, relative, content, term_counts))
            document_frequency.update(set(term_counts))

        ranked: list[dict[str, Any]] = []
        total_documents = max(len(documents), 1)
        for path, relative, content, term_counts in documents:
            searchable = f"{relative}\n{content}".casefold()
            phrase_hits = searchable.count(phrase) if phrase else 0
            lexical_score = 0.0
            matched_terms: list[str] = []
            for term in dict.fromkeys(query_terms):
                frequency = term_counts.get(term, 0)
                if not frequency:
                    continue
                matched_terms.append(term)
                inverse_frequency = math.log(
                    1 + total_documents / (1 + document_frequency[term])
                )
                lexical_score += (1 + math.log(frequency)) * inverse_frequency

            if not phrase_hits and not matched_terms:
                continue
            title = self._knowledge_title(content, path.stem)
            title_text = f"{title} {relative}".casefold()
            title_boost = sum(1.5 for term in set(query_terms) if term in title_text)
            score = phrase_hits * 8.0 + lexical_score + title_boost
            ranked.append(
                {
                    "name": path.name,
                    "path": relative,
                    "title": title,
                    "content": content[:2000],
                    "score": round(score, 4),
                    "match": "phrase" if phrase_hits else "lexical",
                    "matched_terms": matched_terms[:12],
                    "source": "curated_knowledge",
                }
            )

        ranked.sort(key=lambda item: (-item["score"], item["path"]))
        return ranked[:limit] if limit is not None else ranked

    def search_knowledge(
        self,
        query: str,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        """Fuse lexical and optional semantic ranks while preserving Markdown."""
        lexical = self._search_knowledge_lexical(query)
        if self.knowledge_index is None:
            return lexical[:limit] if limit is not None else lexical
        semantic_limit = max((limit or 5) * 4, 20)
        try:
            semantic = [
                item
                for item in self.knowledge_index.search(query, semantic_limit)
                if self._knowledge_path_exists(str(item.get("path") or ""))
            ]
        except Exception:
            logger.exception("Knowledge semantic search failed; using lexical")
            semantic = []
        if not semantic:
            return lexical[:limit] if limit is not None else lexical

        lexical_rank = {
            str(item["path"]): rank
            for rank, item in enumerate(lexical, start=1)
        }
        semantic_rank = {
            str(item["path"]): rank
            for rank, item in enumerate(semantic, start=1)
        }
        lexical_by_path = {str(item["path"]): item for item in lexical}
        semantic_by_path = {str(item["path"]): item for item in semantic}
        fused = []
        for path in lexical_by_path.keys() | semantic_by_path.keys():
            lexical_position = lexical_rank.get(path)
            semantic_position = semantic_rank.get(path)
            score = (
                (1 / (60 + lexical_position) if lexical_position else 0)
                + (1 / (60 + semantic_position) if semantic_position else 0)
            )
            base = dict(
                semantic_by_path.get(path)
                or lexical_by_path[path]
            )
            base["score"] = round(score, 8)
            base["match"] = (
                "hybrid"
                if lexical_position and semantic_position
                else ("semantic" if semantic_position else "lexical")
            )
            base["source"] = "curated_knowledge"
            fused.append(base)
        fused.sort(key=lambda item: (-float(item["score"]), str(item["path"])))
        return fused[:limit] if limit is not None else fused

    def _knowledge_path_exists(self, relative_path: str) -> bool:
        if not relative_path:
            return False
        target = (self.knowledge_dir / relative_path).resolve()
        try:
            target.relative_to(self.knowledge_dir.resolve())
        except ValueError:
            return False
        return target.is_file() and target.suffix.casefold() == ".md"

    def recall(
        self,
        query: str,
        limit: int = 5,
        namespace: str | None = None,
    ) -> list[dict[str, Any]]:
        """Merge authoritative scoped local recall with compatible sidecar results."""
        effective_namespace = namespace or "global"
        project_ids = (
            self._namespace_project_ids(effective_namespace)
            if effective_namespace.startswith("project:")
            else None
        )

        def scope_matches(item: dict[str, Any]) -> bool:
            scope = str(item.get("scope") or "global")
            if scope == "global":
                return True
            return (
                project_ids is not None
                and scope == "project"
                and str(item.get("project_id") or "") in project_ids
            )

        terms = self._search_terms(query)
        records = self._conversation_records()
        local: list[tuple[float, dict[str, Any]]] = []
        for item in records:
            if item["status"] != "active" or not scope_matches(item):
                continue
            text = self._memory_search_text(item)
            score = sum(text.count(term) for term in terms)
            if score <= 0:
                continue
            local.append(
                (
                    float(score),
                    {
                        "text": (
                            f"用户：{item.get('user_input', '')}\n"
                            f"Agent：{json.dumps(item.get('result', {}), ensure_ascii=False)}"
                        )[:4000],
                        "memory_id": item["memory_id"],
                        "scope": item["scope"],
                        "project_id": item.get("project_id"),
                        "source": "bigbox_conversation_jsonl",
                        "score": float(score),
                    },
                )
            )
        local.sort(key=lambda pair: pair[0], reverse=True)
        merged = [item for _score, item in local[:limit]]
        sidecar_safe = not any(
            item["status"] == "forgotten" and scope_matches(item)
            for item in records
        )
        if self.vector_memory is not None and sidecar_safe:
            try:
                semantic = self.vector_memory.search(query, limit, effective_namespace)
                for item in semantic:
                    if not scope_matches(item):
                        continue
                    memory_id = str(item.get("memory_id") or "")
                    if memory_id:
                        try:
                            if self.get_memory(memory_id)["status"] == "forgotten":
                                continue
                        except KeyError:
                            pass
                    if any(
                        memory_id and existing.get("memory_id") == memory_id
                        for existing in merged
                    ):
                        continue
                    merged.append(item)
                    if len(merged) >= limit:
                        break
            except Exception:
                logger.exception("MemPalace recall failed; continuing with local recall")
        return merged[:limit]

    @staticmethod
    def _scope_matches(item: dict[str, Any], namespace: str) -> bool:
        scope = str(item.get("scope") or "global")
        if scope == "global":
            return True
        requested_project = namespace.removeprefix("project:")
        return (
            scope == "project"
            and namespace.startswith("project:")
            and str(item.get("project_id") or "") == requested_project
        )

    def wake_up(self) -> str:
        """Load stable long-term identity context when available."""
        if self.vector_memory is None:
            return ""
        try:
            return self.vector_memory.wake_up()
        except Exception:
            logger.exception("MemPalace wake-up failed; continuing without foundational memory")
            return ""

    def diagnostics(self) -> dict[str, Any]:
        """Expose memory health without making callers know the backend."""
        if self.vector_memory is None:
            return {"backend": "local", "status": "ready"}
        try:
            return self.vector_memory.diagnostics()
        except Exception as exc:
            logger.exception("MemPalace diagnostics failed")
            return {
                "backend": "mempalace",
                "status": "degraded",
                "error": str(exc),
            }

    def start(self) -> None:
        """Start backend recovery without exposing its implementation."""
        if self.vector_memory is not None:
            self.vector_memory.start()
        if self.knowledge_index is not None:
            for path in sorted(self.knowledge_dir.rglob("*.md")):
                if not path.is_file():
                    continue
                content = path.read_text(encoding="utf-8", errors="ignore")
                relative = path.relative_to(self.knowledge_dir).as_posix()
                doc_id = knowledge_doc_id(relative)
                try:
                    register_path = getattr(
                        self.knowledge_index,
                        "set_document_path",
                        None,
                    )
                    if callable(register_path):
                        register_path(doc_id, relative)
                    self.knowledge_index.index_document(
                        doc_id,
                        self._knowledge_title(content, path.stem),
                        content,
                    )
                except Exception:
                    logger.exception(
                        "Knowledge startup sync failed for %s",
                        relative,
                    )

    def shutdown(self, timeout: float = 5.0) -> bool:
        """Give the backend a bounded graceful-shutdown window."""
        memory_closed = True
        if self.vector_memory is not None:
            try:
                memory_closed = self.vector_memory.shutdown(timeout)
            except Exception:
                logger.exception("Conversation memory shutdown failed")
                memory_closed = False
        if self.knowledge_index is not None:
            try:
                self.knowledge_index.close()
            except Exception:
                logger.exception("Knowledge index close failed")
                return False
        return memory_closed

    @property
    def backend_name(self) -> str:
        """Expose the active long-term memory backend for diagnostics."""
        return "mempalace" if self.vector_memory is not None else "local"

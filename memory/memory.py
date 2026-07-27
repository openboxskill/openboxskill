"""Local memory APIs with an extension seam for Qdrant vector memory."""

from __future__ import annotations

import json
import logging
import math
import re
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from memory.knowledge_index import KnowledgeIndex, knowledge_doc_id

logger = logging.getLogger(__name__)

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

# Obvious secret patterns – redact before persisting.
_SECRET_PATTERNS = re.compile(
    r"(fk-[A-Za-z0-9_-]{20,}"          # Factory API key
    r"|sk-[A-Za-z0-9_-]{20,}"          # OpenAI-style key
    r"|ghp_[A-Za-z0-9]{36,}"           # GitHub PAT
    r"|xox[bprs]-[A-Za-z0-9-]+"        # Slack token
    r"|AKIA[A-Z0-9]{16}"               # AWS access key
    r")",
)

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


def _redact_secrets(text: str) -> str:
    """Replace obvious API keys / tokens with [REDACTED]."""
    return _SECRET_PATTERNS.sub("[REDACTED]", text)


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


class MemoryManager:
    """Manage profile, conversations, and plain-text knowledge locally."""

    def __init__(
        self,
        root: str | Path = "memory/data",
        vector_memory: VectorMemory | None = None,
        knowledge_index: KnowledgeIndex | None = None,
    ) -> None:
        self.root = Path(root)
        self.knowledge_dir = self.root.parent / "knowledge"
        self.root.mkdir(parents=True, exist_ok=True)
        self.knowledge_dir.mkdir(parents=True, exist_ok=True)
        self.profile_path = self.root / "user_profile.json"
        self.conversation_path = self.root / "conversations.jsonl"
        self.vector_memory = vector_memory
        self.knowledge_index = knowledge_index

    def save_user_info(self, data: dict[str, Any]) -> dict[str, Any]:
        """Merge user profile fields into local JSON storage."""
        current = self.get_user_info()
        current.update(data)
        self.profile_path.write_text(
            json.dumps(current, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return current

    def get_user_info(self) -> dict[str, Any]:
        """Load the user profile, returning an empty mapping when absent."""
        if not self.profile_path.exists():
            return {}
        return json.loads(self.profile_path.read_text(encoding="utf-8"))

    def add_conversation(
        self,
        user_input: str,
        task_type: str,
        agent: str,
        result: dict[str, Any],
        thread_id: str | None = None,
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
        clean_result = json.loads(
            _redact_secrets(json.dumps(clean_result, ensure_ascii=False))
        )
        safe_input = _redact_secrets(user_input)

        record = {
            "timestamp": datetime.now(UTC).isoformat(),
            "thread_id": thread_id,
            "user_input": safe_input,
            "task_type": task_type,
            "agent": agent,
            "result": clean_result,
        }
        with self.conversation_path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(record, ensure_ascii=False) + "\n")
        if self.vector_memory is not None:
            try:
                self.vector_memory.archive(safe_input, agent, clean_result)
            except Exception:
                logger.exception("MemPalace archive failed; local record was preserved")

    def get_conversations(self, limit: int = 20) -> list[dict[str, Any]]:
        """Return the most recent conversation records."""
        if not self.conversation_path.exists():
            return []
        records = [
            json.loads(line)
            for line in self.conversation_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        return records[-limit:]

    def add_knowledge(self, name: str, content: str) -> Path:
        """Store a UTF-8 Markdown knowledge file using a safe filename."""
        safe_name = Path(name).name
        if safe_name in {"", ".", ".."}:
            raise ValueError("Knowledge filename is invalid")
        path = self.knowledge_dir / safe_name
        path.write_text(content, encoding="utf-8")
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
                    self._knowledge_title(content, path.stem),
                    content,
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
        """Retrieve semantic long-term memories when a backend is configured."""
        if self.vector_memory is None:
            return []
        try:
            return self.vector_memory.search(query, limit, namespace)
        except Exception:
            logger.exception("MemPalace recall failed; continuing without recalled context")
            return []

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

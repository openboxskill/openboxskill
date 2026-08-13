"""Revisioned rolling session summaries with per-thread async exclusion."""

from __future__ import annotations

import asyncio
import json
from collections import defaultdict
from datetime import UTC, datetime
from time import monotonic

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage

from context.session_store import SessionStore
from context.tokens import TiktokenCounter
from core.agent import extract_text_content
from core.safety.approval import redact_sensitive_text
from usage.manager import UsageManager


class SessionSummarizer:
    """Create derived summaries without changing the authoritative messages."""

    def __init__(
        self,
        sessions: SessionStore,
        model: BaseChatModel | None,
        provider: str,
        usage: UsageManager,
        *,
        model_name: str | None = None,
        min_messages: int = 20,
        keep_recent: int = 12,
        max_summary_tokens: int = 1_200,
    ) -> None:
        self.sessions = sessions
        self.model = model
        self.provider = provider
        self.usage = usage
        self.model_name = model_name
        self.min_messages = min_messages
        self.keep_recent = keep_recent
        self.max_summary_tokens = max_summary_tokens
        self.counter = TiktokenCounter()
        self._locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)

    @property
    def enabled(self) -> bool:
        """Local mode deliberately performs no summary model calls."""
        return self.model is not None and self.provider != "local"

    async def update(self, thread_id: str) -> bool:
        """Summarize old messages and commit only against the read revision."""
        if not self.enabled:
            return False
        async with self._locks[thread_id]:
            session = await asyncio.to_thread(self.sessions.load, thread_id)
            messages = list(session.get("messages") or [])
            if len(messages) < self.min_messages:
                return False
            current = dict(session.get("summary") or {})
            try:
                revision = int(current.get("revision", 0))
            except (TypeError, ValueError):
                return False
            covered = {
                str(item)
                for item in (current.get("covers_message_ids") or [])
                if item
            }
            eligible = messages[: -self.keep_recent] if self.keep_recent else messages
            uncovered = [
                item
                for item in eligible
                if str(item.get("id") or "") not in covered
            ]
            if not uncovered:
                return False
            payload = redact_sensitive_text(
                json.dumps(
                    {
                        "existing_summary": current.get("text", ""),
                        "new_messages": [
                            {
                                "id": item.get("id"),
                                "role": item.get("role"),
                                "content": item.get("content", ""),
                            }
                            for item in uncovered
                        ],
                    },
                    ensure_ascii=False,
                    default=str,
                )
            )
            started = monotonic()
            try:
                response = await self.model.ainvoke(
                    [
                        SystemMessage(
                            content=(
                                "滚动总结这段会话，保留用户目标、约束、已确认事实、关键决定、"
                                "未完成事项和稳定偏好。不要加入原文没有的信息，不要输出密钥。"
                            )
                        ),
                        HumanMessage(content=payload),
                    ]
                )
                text = redact_sensitive_text(
                    extract_text_content(response.content).strip()
                )
                if not text:
                    raise ValueError("summarizer returned empty content")
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - summaries never block the main response
                self.usage.record(
                    self.provider,
                    "session_summary",
                    success=False,
                    duration_ms=int((monotonic() - started) * 1000),
                    model=self.model_name,
                    model_tier="fast",
                    route_reason="session_summary_fast_path",
                    task_type="summarization",
                )
                return False
            metadata = getattr(response, "usage_metadata", None) or {}
            self.usage.record(
                self.provider,
                "session_summary",
                success=True,
                duration_ms=int((monotonic() - started) * 1000),
                input_tokens=int(metadata.get("input_tokens", 0)),
                output_tokens=int(metadata.get("output_tokens", 0)),
                model=self.model_name,
                model_tier="fast",
                route_reason="session_summary_fast_path",
                task_type="summarization",
            )
            new_ids = [
                str(item.get("id"))
                for item in uncovered
                if item.get("id")
            ]
            summary = {
                "text": self.counter.truncate(text, self.max_summary_tokens),
                "covers_message_ids": [
                    *[str(item) for item in current.get("covers_message_ids", []) if item],
                    *new_ids,
                ],
                "updated_at": datetime.now(UTC).isoformat(),
                "revision": revision + 1,
            }
            return await asyncio.to_thread(
                self.sessions.compare_and_swap_summary,
                thread_id,
                revision,
                summary,
            )

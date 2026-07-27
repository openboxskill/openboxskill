"""Context selection, budgeting, and thread persistence."""

from __future__ import annotations

import json
from typing import Any
from uuid import uuid4

from context.models import ContextBundle, ContextStats
from context.session_store import SessionStore
from memory.memory import MemoryManager


class ContextEngine:
    """Assemble a bounded prompt context from all available layers."""

    def __init__(
        self,
        memory: MemoryManager,
        session_store: SessionStore,
        *,
        max_characters: int = 24_000,
        recent_message_limit: int = 12,
        long_term_limit: int = 5,
        knowledge_limit: int = 3,
    ) -> None:
        self.memory = memory
        self.sessions = session_store
        self.max_characters = max_characters
        self.recent_message_limit = recent_message_limit
        self.long_term_limit = long_term_limit
        self.knowledge_limit = knowledge_limit

    def recent_messages(
        self,
        thread_id: str,
        incoming: list[dict[str, str]] | None = None,
    ) -> list[dict[str, str]]:
        """Return the authoritative recent thread window."""
        return self.sessions.merge_messages(thread_id, incoming)[
            -self.recent_message_limit :
        ]

    def assemble(
        self,
        *,
        thread_id: str,
        query: str,
        agent: str,
        task_type: str,
        incoming_messages: list[dict[str, str]] | None = None,
        tool_results: list[dict[str, Any]] | None = None,
    ) -> ContextBundle:
        """Collect, prioritize, and render context for one model call."""
        session = self.sessions.load(thread_id)
        recent = self.recent_messages(thread_id, incoming_messages)
        if incoming_messages and recent and recent[-1].get("role") == "user":
            recent = recent[:-1]
        bundle = ContextBundle(
            thread_id=thread_id,
            recent_messages=recent,
            user_profile=self.memory.get_user_info(),
            task_state={
                **session.get("state", {}),
                "current_task_type": task_type,
                "current_agent": agent,
            },
            foundational_memory=self.memory.wake_up(),
            long_term_memories=self.memory.recall(
                query,
                limit=self.long_term_limit,
                namespace=agent,
            ),
            knowledge=self.memory.search_knowledge(query)[: self.knowledge_limit],
            tool_results=tool_results or [],
            stats=ContextStats(budget=self.max_characters),
        )
        bundle.rendered = self._render(bundle)
        return bundle

    def _render(self, bundle: ContextBundle) -> str:
        sections = [
            ("当前任务状态", "task_state", bundle.task_state),
            ("长期身份与核心经历", "foundational_memory", bundle.foundational_memory),
            ("近期对话", "recent_messages", bundle.recent_messages),
            ("用户画像", "profile", bundle.user_profile),
            ("长期记忆", "long_term_memories", bundle.long_term_memories),
            ("知识库", "knowledge", bundle.knowledge),
            ("近期工具结果", "tool_results", bundle.tool_results),
        ]
        output: list[str] = []
        remaining = self.max_characters
        for title, layer, value in sections:
            if not value:
                continue
            separator_size = 1 if output else 0
            if remaining <= separator_size:
                bundle.stats.truncated = True
                break
            remaining -= separator_size
            body = json.dumps(value, ensure_ascii=False, indent=2)
            block = f"## {title}\n{body}\n"
            if len(block) > remaining:
                bundle.stats.truncated = True
                if remaining > len(title) + 10:
                    output.append(block[:remaining])
                    bundle.stats.layers[layer] = 1
                remaining = 0
                break
            output.append(block)
            remaining -= len(block)
            bundle.stats.layers[layer] = len(value) if hasattr(value, "__len__") else 1
        rendered = "\n".join(output)
        bundle.stats.used = len(rendered)
        return rendered

    def record_turn(
        self,
        *,
        thread_id: str,
        incoming_messages: list[dict[str, str]],
        assistant_content: str,
        task_state: dict[str, Any],
    ) -> None:
        """Persist the completed user/assistant turn."""
        messages = self.sessions.merge_messages(thread_id, incoming_messages)
        messages.append(
            {
                "id": str(uuid4()),
                "role": "assistant",
                "content": assistant_content,
            }
        )
        self.sessions.save(thread_id, messages, task_state)

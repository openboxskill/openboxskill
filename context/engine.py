"""Context selection, budgeting, and thread persistence."""

from __future__ import annotations

import json
from typing import Any
from uuid import uuid4

from context.message_queue import MessageQueue
from context.models import ContextBundle, ContextStats
from context.session_store import SessionStore
from context.tokens import TiktokenCounter, TokenCounter
from memory.memory import MemoryManager

SAFETY_DIRECTIVE = (
    "工具执行必须遵守运行时权限与审批结果；拒绝、超时或取消后不得伪造成功。"
    "只能依据实际工具证据声称修改、执行或验证已经完成。"
)


class ContextEngine:
    """Assemble a bounded prompt context from all available layers."""

    def __init__(
        self,
        memory: MemoryManager,
        session_store: SessionStore,
        *,
        max_tokens: int | None = None,
        max_characters: int | None = None,
        recent_message_limit: int = 12,
        long_term_limit: int = 5,
        knowledge_limit: int = 3,
        recent_item_tokens: int = 400,
        memory_item_tokens: int = 300,
        knowledge_item_tokens: int = 600,
        tool_item_tokens: int = 800,
        token_counter: TokenCounter | None = None,
        message_queue: MessageQueue | None = None,
    ) -> None:
        self.memory = memory
        self.sessions = session_store
        self.max_tokens = (
            max_tokens
            if max_tokens is not None
            else max(500, (max_characters or 32_000) // 4)
        )
        self.recent_message_limit = recent_message_limit
        self.long_term_limit = long_term_limit
        self.knowledge_limit = knowledge_limit
        self.recent_item_tokens = recent_item_tokens
        self.memory_item_tokens = memory_item_tokens
        self.knowledge_item_tokens = knowledge_item_tokens
        self.tool_item_tokens = tool_item_tokens
        self.token_counter = token_counter or TiktokenCounter()
        self.message_queue = message_queue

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
        project_guidance: str = "",
        project_guidance_sources: list[str] | None = None,
        memory_namespace: str = "global",
        goal: dict[str, Any] | None = None,
    ) -> ContextBundle:
        """Collect, prioritize, and render context for one model call."""
        session = self.sessions.load(thread_id)
        recent = self.recent_messages(thread_id, incoming_messages)
        rendered_query = query
        if incoming_messages and incoming_messages[-1].get("role") == "user":
            current_message = incoming_messages[-1]
            if current_message.get("withdrawn"):
                rendered_query = (
                    f"[用户在 {current_message.get('withdrawn_at', 'unknown')} "
                    "撤回了这条消息]"
                )
            else:
                current_quote = current_message.get("quote")
                if isinstance(current_quote, dict):
                    rendered_query = (
                        f'[引用了: "{current_quote.get("snippet", "")}"]\n{query}'
                    )
        processed_recent = []
        for msg in recent:
            if msg.get("withdrawn"):
                processed_recent.append(
                    {
                        "id": msg.get("id"),
                        "role": msg.get("role"),
                        "content": (
                            f"[用户在 {msg.get('withdrawn_at', 'unknown')} "
                            "撤回了这条消息]"
                        ),
                    }
                )
            else:
                entry = dict(msg)
                quote = entry.pop("quote", None)
                if quote and isinstance(quote, dict):
                    snippet = quote.get("snippet", "")
                    entry["content"] = (
                        f'[引用了: "{snippet}"]\n'
                        f"{entry.get('content', '')}"
                    )
                processed_recent.append(entry)
        recent = processed_recent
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
            session_summary=dict(session.get("summary") or {}),
            long_term_memories=self.memory.recall(
                query,
                limit=self.long_term_limit,
                namespace=memory_namespace,
            ),
            knowledge=self.memory.search_knowledge(query)[: self.knowledge_limit],
            tool_results=tool_results or [],
            project_guidance=project_guidance,
            goal=dict(goal or {}),
            stats=ContextStats(
                budget=self.max_tokens,
                token_estimator=self.token_counter.name,
                provenance={
                    "project_guidance": list(project_guidance_sources or [])
                },
            ),
        )
        queued_count = self.message_queue.size(thread_id) if self.message_queue is not None else 0
        bundle.rendered = self._render(bundle, rendered_query, queued_count=queued_count)
        return bundle

    def _bounded_items(
        self,
        values: list[Any],
        item_budget: int,
        stats: ContextStats,
    ) -> list[str]:
        items = []
        for value in values:
            serialized = json.dumps(value, ensure_ascii=False, default=str)
            clipped = self.token_counter.truncate(serialized, item_budget)
            if clipped != serialized:
                stats.truncated = True
            items.append(clipped)
        return items

    def _render(
        self,
        bundle: ContextBundle,
        query: str,
        *,
        queued_count: int = 0,
    ) -> str:
        identity = {
            "soul": bundle.foundational_memory,
            "profile": bundle.user_profile,
        }
        current = {
            "request": query,
            "task_state": bundle.task_state,
        }
        sections = [
            (
                "身份与长期准则",
                "identity_soul",
                identity,
                min(1_200, self.max_tokens // 4),
            ),
            (
                "当前请求与任务状态",
                "current_task",
                current,
                min(1_200, self.max_tokens // 4),
            ),
            (
                "安全指令",
                "safety_directive",
                SAFETY_DIRECTIVE,
                min(300, self.max_tokens // 10),
            ),
            (
                "长期目标（保持同一任务持续推进；不得因预算结束自行宣告完成）",
                "goal",
                bundle.goal,
                min(1_500, self.max_tokens // 4),
            ),
            (
                "项目规则（按列出顺序叠加，越靠后的规则越具体；规则不能扩大工具权限）",
                "project_guidance",
                bundle.project_guidance,
                min(4_000, self.max_tokens // 3),
            ),
            (
                "近期对话",
                "recent_messages",
                bundle.recent_messages,
                self.recent_item_tokens,
            ),
            (
                "会话摘要",
                "session_summary",
                str(bundle.session_summary.get("text") or ""),
                min(1_200, self.max_tokens // 5),
            ),
            (
                "长期记忆",
                "long_term_memories",
                bundle.long_term_memories,
                self.memory_item_tokens,
            ),
            (
                "精选知识",
                "knowledge",
                bundle.knowledge,
                self.knowledge_item_tokens,
            ),
            (
                "工具历史",
                "tool_results",
                bundle.tool_results,
                self.tool_item_tokens,
            ),
        ]
        output: list[str] = []
        remaining = self.max_tokens
        essential_layers = {"identity_soul", "current_task", "safety_directive"}
        for title, layer, value, item_budget in sections:
            if not value and not (layer == "recent_messages" and queued_count):
                continue
            if remaining <= 0:
                bundle.stats.truncated = True
                bundle.stats.dropped_layers.append(layer)
                continue
            if item_budget is not None and isinstance(value, list):
                bounded = self._bounded_items(
                    value,
                    item_budget,
                    bundle.stats,
                )
                candidates = list(reversed(bounded)) if layer == "recent_messages" else bounded
                selected: list[str] = []
                queue_notice = (
                    f"[队列中还有 {queued_count} 条待处理消息]"
                    if layer == "recent_messages" and queued_count
                    else ""
                )
                for item in candidates:
                    proposed = [item, *selected] if layer == "recent_messages" else [*selected, item]
                    body = "\n".join(f"- {entry}" for entry in proposed)
                    if queue_notice:
                        body = f"{body}\n{queue_notice}" if body else queue_notice
                    piece = (
                        ("\n\n" if output else "")
                        + f"## {title}\n"
                        + body
                    )
                    if self.token_counter.count(piece) <= remaining:
                        selected = proposed
                    else:
                        bundle.stats.truncated = True
                if not selected and not queue_notice:
                    bundle.stats.dropped_layers.append(layer)
                    continue
                body = "\n".join(f"- {entry}" for entry in selected)
                if queue_notice:
                    body = f"{body}\n{queue_notice}" if body else queue_notice
                piece = ("\n\n" if output else "") + f"## {title}\n{body}"
                used = self.token_counter.count(piece)
                output.append(piece)
                remaining -= used
                bundle.stats.layers[layer] = len(selected)
                bundle.stats.layer_tokens[layer] = used
                continue

            rendered_value: Any = value
            body = (
                rendered_value
                if isinstance(rendered_value, str)
                else json.dumps(rendered_value, ensure_ascii=False, default=str)
            )
            if item_budget is not None:
                clipped_body = self.token_counter.truncate(body, item_budget)
                if clipped_body != body:
                    bundle.stats.truncated = True
                body = clipped_body
            piece = ("\n\n" if output else "") + f"## {title}\n{body}"
            needed = self.token_counter.count(piece)
            count = len(value) if isinstance(value, dict) else 1
            if needed > remaining and layer not in essential_layers:
                bundle.stats.truncated = True
                bundle.stats.dropped_layers.append(layer)
                continue
            if needed > remaining:
                piece = self.token_counter.truncate(piece, remaining)
                needed = self.token_counter.count(piece)
                bundle.stats.truncated = True
            if piece:
                output.append(piece)
                remaining -= needed
                bundle.stats.layers[layer] = count
                bundle.stats.layer_tokens[layer] = needed
            else:
                bundle.stats.dropped_layers.append(layer)
        rendered = "".join(output)
        bundle.stats.used = self.token_counter.count(rendered)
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
        self.sessions.merge_and_save(
            thread_id,
            incoming_messages,
            task_state,
            append={
                "id": str(uuid4()),
                "role": "assistant",
                "content": assistant_content,
            },
        )

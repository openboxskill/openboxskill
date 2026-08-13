"""Deterministic task classification and configurable follow-up inheritance."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import ClassVar

from core.execution_intent import analyze_execution_intent
from core.routing.models import RouteDecision, TaskType

DEFAULT_KEYWORDS: dict[TaskType, tuple[str, ...]] = {
    "conversation": ("你好", "您好", "嗨", "在吗", "聊聊"),
    "coding": (
        "代码",
        "编程",
        "python",
        "开发",
        "debug",
        "bug",
        "程序",
        "codex",
        "factory",
        "droid",
        "kimi",
        "cursor",
        "代码执行",
        "文件操作",
        "文件",
        "终端",
        "命令",
        "工具调用",
        "调用工具",
        "跑代码",
        "单元测试",
    ),
    "automation": (
        "自动化",
        "n8n",
        "workflow",
        "工作流",
        "定时",
        "批处理",
        "检查所有",
    ),
    "research": (
        "研究",
        "调研",
        "资料",
        "知识",
        "搜索",
        "学习",
        "了解",
        "兼容性",
    ),
    "writing": (
        "写一篇",
        "写一篇文章",
        "写文章",
        "撰写文章",
        "创意文案",
        "产品文案",
        "广告文案",
        "写文案",
        "写小说",
        "写故事",
        "短故事",
        "小说创作",
        "故事创作",
        "创意方案",
        "写方案",
        "撰写方案",
        "撰写一份",
        "产品方案",
        "创业计划",
        "产品介绍",
    ),
    "analysis": ("分析", "评估", "比较", "复盘", "决策", "诊断"),
}

DEFAULT_AGENT_MAP: dict[TaskType, str] = {
    "conversation": "manager_agent",
    "research": "knowledge_agent",
    "coding": "work_agent",
    "writing": "creative_agent",
    "analysis": "knowledge_agent",
    "automation": "work_agent",
}

FOLLOW_UP_MARKERS: dict[str, tuple[str, ...]] = {
    "zh-CN": (
        "继续",
        "刚才",
        "上面",
        "这个",
        "那个",
        "它",
        "按之前",
        "再改",
        "接着",
    ),
    "en": (
        "continue",
        "as before",
        "keep going",
        "revise again",
        "the previous one",
    ),
}

@dataclass(frozen=True, slots=True)
class FollowUpPolicy:
    """Locale profiles plus caller-owned markers used to recognize follow-ups."""

    locales: tuple[str, ...] = ("zh-CN",)
    extra_markers: tuple[str, ...] = ()

    @property
    def markers(self) -> tuple[str, ...]:
        ordered = (
            marker
            for locale in self.locales
            for marker in FOLLOW_UP_MARKERS.get(locale, ())
        )
        return tuple(dict.fromkeys((*ordered, *self.extra_markers)))

    def matches(self, request: str) -> bool:
        normalized = request.casefold()
        for marker in self.markers:
            folded = marker.casefold()
            if folded.isascii():
                if re.search(rf"(?<!\w){re.escape(folded)}(?!\w)", normalized):
                    return True
            elif folded in normalized:
                return True
        return False


class AgentRouter:
    """Transparent keyword router with configurable follow-up inheritance."""

    _keywords: ClassVar[Mapping[TaskType, tuple[str, ...]]] = DEFAULT_KEYWORDS
    _agent_map: ClassVar[Mapping[TaskType, str]] = DEFAULT_AGENT_MAP

    def __init__(
        self,
        *,
        keywords: Mapping[TaskType, tuple[str, ...]] | None = None,
        agent_map: Mapping[TaskType, str] | None = None,
        follow_up_policy: FollowUpPolicy | None = None,
    ) -> None:
        self.keywords = keywords or self._keywords
        self.agent_map = agent_map or self._agent_map
        self.follow_up_policy = follow_up_policy or FollowUpPolicy()

    def action_intent_route(self, request: str) -> RouteDecision | None:
        """Force operational changes and capability diagnostics to Work Agent."""
        signals = analyze_execution_intent(request)
        if signals.capability_diagnostic:
            return RouteDecision(
                "coding",
                self.agent_map["coding"],
                "动作意图护栏：检查执行能力或权限",
            )
        if signals.operational_route:
            return RouteDecision(
                "coding",
                self.agent_map["coding"],
                (
                    "动作意图护栏："
                    f"{signals.matched_write_marker} {signals.matched_target}"
                ),
            )
        return None

    def route(self, request: str) -> RouteDecision:
        """Classify a request using transparent keyword scoring."""
        action_route = self.action_intent_route(request)
        if action_route is not None:
            return action_route
        normalized = request.casefold()
        scores = {
            task_type: sum(keyword.casefold() in normalized for keyword in keywords)
            for task_type, keywords in self.keywords.items()
        }
        task_type = max(scores, key=scores.get)  # type: ignore[arg-type]
        if scores[task_type] == 0:
            task_type = "conversation"
            reason = "普通对话，由知知直接回应"
        else:
            hits = [
                keyword
                for keyword in self.keywords[task_type]
                if keyword.casefold() in normalized
            ]
            reason = f"命中关键词：{', '.join(hits)}"
        return RouteDecision(task_type, self.agent_map[task_type], reason)

    def route_with_context(
        self,
        request: str,
        recent_context: list[dict[str, str]] | None = None,
    ) -> RouteDecision:
        """Route the latest message; inherit one prior intent only for follow-ups."""
        current = self.route(request)
        if self.follow_up_policy.matches(request) and current.task_type == "conversation":
            previous_user = next(
                (
                    item["content"]
                    for item in reversed((recent_context or [])[-6:])
                    if item.get("role") == "user" and item.get("content")
                ),
                "",
            )
            if previous_user:
                previous = self.route(previous_user)
                if previous.task_type != "conversation":
                    return RouteDecision(
                        previous.task_type,
                        previous.agent_name,
                        f"跟进最近用户意图：{previous.reason}",
                    )
        return current

"""Task classification and specialist Agent routing."""

from __future__ import annotations

from dataclasses import dataclass
from typing import ClassVar, Literal

TaskType = Literal[
    "conversation",
    "research",
    "coding",
    "writing",
    "analysis",
    "automation",
]


@dataclass(frozen=True, slots=True)
class RouteDecision:
    """Auditable routing result."""

    task_type: TaskType
    agent_name: str
    reason: str


class AgentRouter:
    """Deterministic first-stage router; replaceable with structured LLM routing."""

    _keywords: ClassVar[dict[TaskType, tuple[str, ...]]] = {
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
        ),
        "automation": ("自动化", "n8n", "workflow", "工作流", "定时", "批处理"),
        "research": ("研究", "调研", "资料", "知识", "搜索", "学习"),
        "writing": (
            "写一篇文章",
            "写文章",
            "撰写文章",
            "创意文案",
            "产品文案",
            "广告文案",
            "写文案",
            "写小说",
            "写故事",
            "小说创作",
            "故事创作",
            "创意方案",
            "写方案",
            "撰写方案",
            "创业计划",
            "产品介绍",
        ),
        "analysis": ("分析", "评估", "比较", "复盘", "决策", "诊断"),
    }
    _agent_map: ClassVar[dict[TaskType, str]] = {
        "conversation": "manager_agent",
        "research": "knowledge_agent",
        "coding": "work_agent",
        "writing": "creative_agent",
        "analysis": "knowledge_agent",
        "automation": "work_agent",
    }

    def route(self, request: str) -> RouteDecision:
        """Classify a request using transparent keyword scoring."""
        normalized = request.casefold()
        scores = {
            task_type: sum(keyword in normalized for keyword in keywords)
            for task_type, keywords in self._keywords.items()
        }
        task_type = max(scores, key=scores.get)  # type: ignore[arg-type]
        if scores[task_type] == 0:
            task_type = "conversation"
            reason = "普通对话，由知知直接回应"
        else:
            hits = [
                keyword
                for keyword in self._keywords[task_type]
                if keyword in normalized
            ]
            reason = f"命中关键词：{', '.join(hits)}"
        return RouteDecision(task_type, self._agent_map[task_type], reason)

    def route_with_context(
        self,
        request: str,
        recent_context: list[dict[str, str]] | None = None,
    ) -> RouteDecision:
        """Route the latest message; inherit one prior intent only for follow-ups."""
        recent_context = recent_context or []
        current = self.route(request)
        follow_up_markers = (
            "继续",
            "刚才",
            "上面",
            "这个",
            "那个",
            "它",
            "按之前",
            "再改",
            "接着",
        )
        is_follow_up = any(marker in request for marker in follow_up_markers)
        if is_follow_up and current.task_type == "conversation":
            previous_user = next(
                (
                    item["content"]
                    for item in reversed(recent_context[-6:])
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

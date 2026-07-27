"""Knowledge and research Agent."""

from __future__ import annotations

from core.agent import BaseAgent
from core.prompts import load_agent_prompt


class KnowledgeAgent(BaseAgent):
    """Handles research, analysis, and future retrieval-augmented generation."""

    def __init__(
        self,
        model=None,
        model_provider: str = "local",
        tools=None,
        usage=None,
        tool_output_store=None,
    ) -> None:
        super().__init__(
            name="knowledge_agent",
            role="知识库Agent",
            system_prompt=load_agent_prompt(
                "knowledge_agent",
                (
                    "你负责研究、知识检索和分析。先说最关键的判断，再解释它为什么成立。"
                    "事实、推断和未知信息要分清，但不要为了显得专业而堆满固定栏目。"
                ),
            ),
            model=model,
            model_provider=model_provider,
            tools=tools or [],
            usage=usage,
            tool_output_store=tool_output_store,
        )

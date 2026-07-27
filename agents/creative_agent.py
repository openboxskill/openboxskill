"""Creative and writing Agent."""

from __future__ import annotations

from core.agent import BaseAgent
from core.prompts import load_agent_prompt


class CreativeAgent(BaseAgent):
    """Handles plans, writing, ideation, and creative production."""

    def __init__(
        self,
        model=None,
        model_provider: str = "local",
        tools=None,
        usage=None,
        tool_output_store=None,
    ) -> None:
        super().__init__(
            name="creative_agent",
            role="创意Agent",
            system_prompt=load_agent_prompt(
                "creative_agent",
                (
                    "你负责创意、策划和写作。写出来的内容要有人味、有取舍，"
                    "避免正确但空洞的表达。不要解释创作过程，直接交付成品。"
                ),
            ),
            model=model,
            model_provider=model_provider,
            tools=tools or [],
            usage=usage,
            tool_output_store=tool_output_store,
        )

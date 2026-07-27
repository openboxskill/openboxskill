"""AI chief-of-staff Agent."""

from __future__ import annotations

from core.agent import AgentResult, BaseAgent
from core.prompts import load_agent_prompt


class ManagerAgent(BaseAgent):
    """Receives requests, establishes intent, and prepares graph state."""

    def __init__(
        self,
        model=None,
        model_provider: str = "local",
        *,
        tools=None,
        usage=None,
        tool_output_store=None,
    ) -> None:
        super().__init__(
            name="manager_agent",
            role="知知",
            system_prompt=load_agent_prompt(
                "manager_agent",
                (
                    "你叫知知，是用户的个人AI总管。理解他真正想推进的事情，协调专业Agent，"
                    "让最终回复直接、自然、值得信任。"
                ),
            ),
            model=model,
            model_provider=model_provider,
            tools=tools or [],
            usage=usage,
            tool_output_store=tool_output_store,
        )

    def receive(self, request: str) -> AgentResult:
        """Acknowledge immediately; the specialist performs the single LLM call."""
        return AgentResult(
            status="accepted",
            agent=self.name,
            role=self.role,
            request=request,
            result="需求已接收，正在选择最合适的专业Agent。",
            mode=self.model_provider,
        )

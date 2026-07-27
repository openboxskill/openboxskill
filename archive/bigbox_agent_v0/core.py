"""Coordinator for multiple named agents."""

from __future__ import annotations

from .agent import Agent


class AgentCore:
    def __init__(self) -> None:
        self._agents: dict[str, Agent] = {}

    def register(self, agent: Agent, *, replace: bool = False) -> Agent:
        if agent.name in self._agents and not replace:
            raise ValueError(f"Agent already registered: {agent.name}")
        self._agents[agent.name] = agent
        return agent

    def get(self, name: str) -> Agent:
        try:
            return self._agents[name]
        except KeyError as exc:
            raise KeyError(f"Unknown agent: {name}") from exc

    def run(self, agent_name: str, prompt: str) -> str:
        return self.get(agent_name).run(prompt)

    def names(self) -> list[str]:
        return sorted(self._agents)


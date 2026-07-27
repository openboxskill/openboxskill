import pytest

from bigbox_agent import Agent, AgentCore, InMemoryStore, ModelResponse, Tool, ToolCall
from bigbox_agent.tools import ToolRegistry


class ToolCallingModel:
    def __init__(self) -> None:
        self.calls = 0

    def complete(self, messages, tools):
        self.calls += 1
        if self.calls == 1:
            return ModelResponse(tool_calls=[ToolCall("add", {"left": 2, "right": 3})])
        return ModelResponse(content=f"result={messages[-1].content}")


def test_core_routes_to_multiple_agents():
    memory = InMemoryStore()
    model = ToolCallingModel()
    tools = ToolRegistry()
    tools.register(Tool("add", "Add numbers", lambda left, right: left + right))
    core = AgentCore()
    core.register(Agent("math", "Calculate.", model, memory, tools))

    assert core.run("math", "2+3") == "result=5"
    assert core.names() == ["math"]
    assert [message.role for message in memory.load("math")] == ["user", "tool", "assistant"]


def test_duplicate_agent_is_rejected():
    memory = InMemoryStore()
    model = ToolCallingModel()
    core = AgentCore()
    core.register(Agent("same", "First.", model, memory))

    with pytest.raises(ValueError, match="already registered"):
        core.register(Agent("same", "Second.", model, memory))


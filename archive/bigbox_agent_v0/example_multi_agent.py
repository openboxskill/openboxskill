"""Run two independent agents with shared storage and different namespaces."""

from bigbox_agent import Agent, AgentCore, FileMemory, Tool, ToolRegistry
from bigbox_agent.providers import EchoModel


def word_count(text: str) -> dict[str, int]:
    return {"words": len(text.split())}


memory = FileMemory()
tools = ToolRegistry()
tools.register(
    Tool(
        name="word_count",
        description="Count words in text.",
        handler=word_count,
        parameters={
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
        },
    )
)

core = AgentCore()
core.register(Agent("writer", "You write concise drafts.", EchoModel(), memory, tools))
core.register(Agent("reviewer", "You review drafts critically.", EchoModel(), memory))

print(core.run("writer", "Draft a launch note"))
print(core.run("reviewer", "Review the launch note"))


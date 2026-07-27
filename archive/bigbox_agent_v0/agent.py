"""Agent definition and execution loop."""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from .models import Message
from .protocols import LanguageModel, MemoryStore
from .tools import ToolRegistry


@dataclass(slots=True)
class Agent:
    name: str
    instructions: str
    model: LanguageModel
    memory: MemoryStore
    tools: ToolRegistry = field(default_factory=ToolRegistry)
    memory_window: int = 30
    max_tool_rounds: int = 5

    def run(self, prompt: str) -> str:
        user_message = Message(role="user", content=prompt)
        self.memory.append(self.name, user_message)
        history = self.memory.load(self.name, self.memory_window)
        messages = [Message(role="system", content=self.instructions), *history]

        for _ in range(self.max_tool_rounds + 1):
            response = self.model.complete(messages, self.tools.all())
            if not response.tool_calls:
                assistant = Message(role="assistant", content=response.content)
                self.memory.append(self.name, assistant)
                return response.content

            if response.content:
                messages.append(Message(role="assistant", content=response.content))

            for call in response.tool_calls:
                try:
                    result = self.tools.get(call.name).invoke(call.arguments)
                    content = json.dumps(result, ensure_ascii=False, default=str)
                # A third-party tool must not terminate the entire agent loop.
                except Exception as exc:  # noqa: BLE001
                    content = json.dumps(
                        {"error": type(exc).__name__, "message": str(exc)},
                        ensure_ascii=False,
                    )
                tool_message = Message(
                    role="tool",
                    name=call.name,
                    content=content,
                    metadata={"call_id": call.call_id},
                )
                messages.append(tool_message)
                self.memory.append(self.name, tool_message)

        raise RuntimeError(f"Agent '{self.name}' exceeded max tool rounds")

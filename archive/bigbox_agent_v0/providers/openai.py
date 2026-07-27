"""Optional OpenAI adapter. Install with: pip install -e .[openai]"""

from __future__ import annotations

import json
import os
from collections.abc import Sequence
from typing import Any

from ..models import Message, ModelResponse, ToolCall
from ..tools import Tool


class OpenAIModel:
    def __init__(
        self,
        model: str | None = None,
        api_key: str | None = None,
        client: Any | None = None,
    ) -> None:
        if client is None:
            try:
                from openai import OpenAI
            except ImportError as exc:
                raise RuntimeError("Install OpenAI support with: pip install -e .[openai]") from exc
            client = OpenAI(api_key=api_key or os.getenv("OPENAI_API_KEY"))
        self.client = client
        self.model = model or os.getenv("OPENAI_MODEL", "gpt-4.1-mini")

    def complete(self, messages: Sequence[Message], tools: Sequence[Tool]) -> ModelResponse:
        payload = [
            {
                "role": message.role,
                "content": message.content,
                **({"name": message.name} if message.name else {}),
            }
            for message in messages
        ]
        response = self.client.chat.completions.create(
            model=self.model,
            messages=payload,
            tools=[tool.schema() for tool in tools] or None,
        )
        message = response.choices[0].message
        calls = [
            ToolCall(
                name=call.function.name,
                arguments=json.loads(call.function.arguments or "{}"),
                call_id=call.id,
            )
            for call in (message.tool_calls or [])
        ]
        return ModelResponse(content=message.content or "", tool_calls=calls)

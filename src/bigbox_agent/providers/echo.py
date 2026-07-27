"""Offline model used by the demo and tests."""

from __future__ import annotations

from collections.abc import Sequence

from ..models import Message, ModelResponse
from ..tools import Tool


class EchoModel:
    def complete(self, messages: Sequence[Message], tools: Sequence[Tool]) -> ModelResponse:
        last_user = next(message for message in reversed(messages) if message.role == "user")
        return ModelResponse(content=f"Echo: {last_user.content}")

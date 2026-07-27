"""Stable extension interfaces for model and memory providers."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol

from .models import Message, ModelResponse
from .tools import Tool


class LanguageModel(Protocol):
    def complete(self, messages: Sequence[Message], tools: Sequence[Tool]) -> ModelResponse:
        """Return the next assistant response or requested tool calls."""


class MemoryStore(Protocol):
    def load(self, namespace: str, limit: int | None = None) -> list[Message]:
        """Load messages for a namespace."""

    def append(self, namespace: str, message: Message) -> None:
        """Persist one message."""

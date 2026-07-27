"""Replaceable token estimation for bounded prompt assembly."""

from __future__ import annotations

from functools import lru_cache
from typing import Protocol

import tiktoken


class TokenCounter(Protocol):
    """Minimal tokenizer contract used by the Context Engine."""

    name: str

    def count(self, text: str) -> int:
        """Return the estimated number of model input tokens."""

    def truncate(self, text: str, budget: int) -> str:
        """Return a prefix whose estimated size does not exceed the budget."""


@lru_cache(maxsize=4)
def _encoding(name: str):
    return tiktoken.get_encoding(name)


class TiktokenCounter:
    """Fast, deterministic estimator; it is not provider billing truth."""

    def __init__(self, encoding_name: str = "cl100k_base") -> None:
        self.name = encoding_name
        self._encoding = _encoding(encoding_name)

    def count(self, text: str) -> int:
        return len(self._encoding.encode(text))

    def truncate(self, text: str, budget: int) -> str:
        if budget <= 0:
            return ""
        tokens = self._encoding.encode(text)
        if len(tokens) <= budget:
            return text
        return self._encoding.decode(tokens[:budget])

    def slice(self, text: str, offset: int, limit: int) -> str:
        """Decode an exact token page without treating a character offset as tokens."""
        tokens = self._encoding.encode(text)
        return self._encoding.decode(tokens[offset : offset + limit])

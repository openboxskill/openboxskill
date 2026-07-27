"""Search provider contract reserved for future web/search integrations."""

from __future__ import annotations

from typing import Any, Protocol


class SearchProvider(Protocol):
    """Contract implemented by a future web or enterprise search provider."""

    def search(self, query: str, limit: int = 5) -> list[dict[str, Any]]:
        """Search external content."""


class SearchTool:
    """Delegates search to an explicitly configured provider."""

    def __init__(self, provider: SearchProvider | None = None) -> None:
        self.provider = provider

    def search(self, query: str, limit: int = 5) -> list[dict[str, Any]]:
        """Run search, failing clearly until a provider is configured."""
        if self.provider is None:
            raise RuntimeError("Search provider is not configured")
        return self.provider.search(query, limit)


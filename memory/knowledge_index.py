"""Independent derived-index contract for curated Markdown knowledge."""

from __future__ import annotations

import hashlib
from typing import Any, Protocol


class KnowledgeIndex(Protocol):
    """Index curated documents without owning their authoritative content."""

    def index_document(
        self,
        doc_id: str,
        title: str,
        content: str,
    ) -> bool:
        """Upsert one Markdown-derived document."""

    def delete_document(self, doc_id: str) -> bool:
        """Delete all derived entries for one document."""

    def search(
        self,
        query: str,
        limit: int = 5,
    ) -> list[dict[str, Any]]:
        """Return derived semantic matches."""

    def diagnostics(self) -> dict[str, Any]:
        """Return index availability and implementation details."""

    def close(self) -> None:
        """Release local or remote index resources."""


def knowledge_doc_id(relative_path: str) -> str:
    """Return a stable ID from the authoritative relative Markdown path."""
    normalized = relative_path.replace("\\", "/").strip("/")
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()

"""Optional Qdrant-derived index for curated Markdown knowledge."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol
from uuid import NAMESPACE_URL, uuid5

from config.settings import Settings
from context.tokens import TiktokenCounter
from memory.knowledge_index import KnowledgeIndex

COLLECTION_NAME = "bigbox_curated_knowledge_v1"
CHUNK_TOKENS = 400
CHUNK_OVERLAP_TOKENS = 40


class EmbeddingProvider(Protocol):
    dimension: int

    def embed_documents(self, texts: list[str]) -> list[list[float]]: ...

    def embed_query(self, text: str) -> list[float]: ...


@dataclass(frozen=True, slots=True)
class KnowledgePoint:
    point_id: str
    vector: list[float]
    payload: dict[str, Any]


class VectorBackend(Protocol):
    def ensure_collection(self, dimension: int) -> None: ...

    def list_document(self, doc_id: str) -> list[dict[str, Any]]: ...

    def upsert(self, points: list[KnowledgePoint]) -> None: ...

    def delete_ids(self, point_ids: list[str]) -> None: ...

    def delete_document(self, doc_id: str) -> bool: ...

    def search(self, vector: list[float], limit: int) -> list[dict[str, Any]]: ...

    def diagnostics(self) -> dict[str, Any]: ...

    def close(self) -> None: ...


class FastEmbedProvider:
    """Lazy optional local embedding provider."""

    def __init__(self, model_name: str) -> None:
        from fastembed import TextEmbedding

        supported = {
            str(item["model"]): int(item["dim"])
            for item in TextEmbedding.list_supported_models()
            if item.get("model") and item.get("dim")
        }
        if model_name not in supported:
            raise ValueError(f"Unsupported FastEmbed model: {model_name}")
        self.dimension = supported[model_name]
        self.model_name = model_name
        self._model = TextEmbedding(model_name=model_name)

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [item.tolist() for item in self._model.embed(texts)]

    def embed_query(self, text: str) -> list[float]:
        return self.embed_documents([text])[0]


class QdrantBackend:
    """Small adapter around qdrant-client so index logic remains testable."""

    def __init__(
        self,
        *,
        path: Path | None = None,
        url: str | None = None,
        api_key: str | None = None,
    ) -> None:
        from qdrant_client import QdrantClient

        self._client = (
            QdrantClient(path=str(path))
            if path is not None
            else QdrantClient(url=url, api_key=api_key)
        )

    def ensure_collection(self, dimension: int) -> None:
        from qdrant_client import models

        if not self._client.collection_exists(COLLECTION_NAME):
            self._client.create_collection(
                collection_name=COLLECTION_NAME,
                vectors_config=models.VectorParams(
                    size=dimension,
                    distance=models.Distance.COSINE,
                ),
            )

    @staticmethod
    def _doc_filter(doc_id: str):
        from qdrant_client import models

        return models.Filter(
            must=[
                models.FieldCondition(
                    key="doc_id",
                    match=models.MatchValue(value=doc_id),
                )
            ]
        )

    def list_document(self, doc_id: str) -> list[dict[str, Any]]:
        points, _ = self._client.scroll(
            collection_name=COLLECTION_NAME,
            scroll_filter=self._doc_filter(doc_id),
            limit=10_000,
            with_payload=True,
            with_vectors=False,
        )
        return [
            {"id": str(point.id), "payload": dict(point.payload or {})}
            for point in points
        ]

    def upsert(self, points: list[KnowledgePoint]) -> None:
        from qdrant_client import models

        self._client.upsert(
            collection_name=COLLECTION_NAME,
            points=[
                models.PointStruct(
                    id=point.point_id,
                    vector=point.vector,
                    payload=point.payload,
                )
                for point in points
            ],
            wait=True,
        )

    def delete_ids(self, point_ids: list[str]) -> None:
        if not point_ids:
            return
        from qdrant_client import models

        self._client.delete(
            collection_name=COLLECTION_NAME,
            points_selector=models.PointIdsList(points=point_ids),
            wait=True,
        )

    def delete_document(self, doc_id: str) -> bool:
        from qdrant_client import models

        existed = bool(self.list_document(doc_id))
        self._client.delete(
            collection_name=COLLECTION_NAME,
            points_selector=models.FilterSelector(
                filter=self._doc_filter(doc_id)
            ),
            wait=True,
        )
        return existed

    def search(self, vector: list[float], limit: int) -> list[dict[str, Any]]:
        response = self._client.query_points(
            collection_name=COLLECTION_NAME,
            query=vector,
            limit=limit,
            with_payload=True,
        )
        return [
            {
                "id": str(point.id),
                "score": float(point.score),
                "payload": dict(point.payload or {}),
            }
            for point in response.points
        ]

    def diagnostics(self) -> dict[str, Any]:
        return {
            "backend": "qdrant",
            "status": "ready",
            "collection": COLLECTION_NAME,
        }

    def close(self) -> None:
        self._client.close()


class QdrantKnowledgeIndex:
    """Chunk, embed, and update curated documents without owning Markdown."""

    def __init__(
        self,
        backend: VectorBackend,
        embedder: EmbeddingProvider,
    ) -> None:
        self.backend = backend
        self.embedder = embedder
        self.counter = TiktokenCounter()
        self._paths: dict[str, str] = {}
        self.backend.ensure_collection(embedder.dimension)

    def set_document_path(self, doc_id: str, relative_path: str) -> None:
        self._paths[doc_id] = relative_path.replace("\\", "/")

    def index_document(
        self,
        doc_id: str,
        title: str,
        content: str,
    ) -> bool:
        content_hash = hashlib.sha256(content.encode("utf-8")).hexdigest()
        old = self.backend.list_document(doc_id)
        if old and all(
            item.get("payload", {}).get("content_hash") == content_hash
            for item in old
        ):
            return True
        chunks = self._chunks(content)
        vectors = self.embedder.embed_documents(chunks)
        path = self._paths.get(doc_id, doc_id)
        points = []
        for order, (chunk, vector) in enumerate(zip(chunks, vectors, strict=True)):
            chunk_key = f"{doc_id}\0{content_hash}\0{order}"
            chunk_id = hashlib.sha256(chunk_key.encode("utf-8")).hexdigest()
            points.append(
                KnowledgePoint(
                    point_id=str(uuid5(NAMESPACE_URL, chunk_id)),
                    vector=vector,
                    payload={
                        "doc_id": doc_id,
                        "path": path,
                        "title": title,
                        "chunk": chunk,
                        "order": order,
                        "content_hash": content_hash,
                        "chunk_id": chunk_id,
                    },
                )
            )
        self.backend.upsert(points)
        new_ids = {point.point_id for point in points}
        stale_ids = [
            str(item["id"])
            for item in old
            if str(item["id"]) not in new_ids
        ]
        self.backend.delete_ids(stale_ids)
        return True

    def delete_document(self, doc_id: str) -> bool:
        self._paths.pop(doc_id, None)
        return self.backend.delete_document(doc_id)

    def search(self, query: str, limit: int = 5) -> list[dict[str, Any]]:
        matches = self.backend.search(
            self.embedder.embed_query(query),
            max(limit * 4, limit),
        )
        results = []
        seen_paths = set()
        for item in matches:
            payload = dict(item.get("payload") or {})
            path = str(payload.get("path") or "")
            if not path or path in seen_paths:
                continue
            seen_paths.add(path)
            results.append(
                {
                    "name": Path(path).name,
                    "path": path,
                    "title": str(payload.get("title") or Path(path).stem),
                    "content": str(payload.get("chunk") or ""),
                    "score": float(item.get("score", 0.0)),
                    "match": "semantic",
                    "source": "curated_knowledge",
                    "content_hash": payload.get("content_hash"),
                    "order": payload.get("order"),
                }
            )
            if len(results) >= limit:
                break
        return results

    def diagnostics(self) -> dict[str, Any]:
        return {
            **self.backend.diagnostics(),
            "embedding_dimension": self.embedder.dimension,
        }

    def close(self) -> None:
        self.backend.close()

    def _chunks(self, content: str) -> list[str]:
        total = self.counter.count(content)
        if total <= CHUNK_TOKENS:
            return [content]
        chunks = []
        offset = 0
        step = CHUNK_TOKENS - CHUNK_OVERLAP_TOKENS
        while offset < total:
            chunks.append(self.counter.slice(content, offset, CHUNK_TOKENS))
            offset += step
        return chunks


class UnavailableKnowledgeIndex:
    """Feature-on fallback that keeps lexical retrieval operational."""

    def __init__(self, reason: str) -> None:
        self.reason = reason

    def index_document(self, doc_id: str, title: str, content: str) -> bool:
        return False

    def delete_document(self, doc_id: str) -> bool:
        return False

    def search(self, query: str, limit: int = 5) -> list[dict[str, Any]]:
        return []

    def diagnostics(self) -> dict[str, Any]:
        return {
            "backend": "qdrant",
            "status": "unavailable",
            "reason": self.reason,
        }

    def close(self) -> None:
        return None


def build_qdrant_knowledge_index(settings: Settings) -> KnowledgeIndex:
    """Build the optional experiment, degrading to lexical on missing extras."""
    try:
        embedder = FastEmbedProvider(settings.knowledge_embedding_model)
        backend = QdrantBackend(
            path=(
                settings.bigbox_memory_dir / "qdrant"
                if settings.knowledge_qdrant_mode == "local"
                else None
            ),
            url=(
                settings.qdrant_url
                if settings.knowledge_qdrant_mode == "remote"
                else None
            ),
            api_key=settings.qdrant_api_key,
        )
        return QdrantKnowledgeIndex(backend, embedder)
    except Exception as exc:  # noqa: BLE001 - feature flag must fall back to lexical
        return UnavailableKnowledgeIndex(type(exc).__name__)

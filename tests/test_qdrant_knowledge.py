"""Derived Qdrant indexing and hybrid rank-fusion behavior."""

from __future__ import annotations

from config.settings import Settings
from memory.memory import MemoryManager
from memory.qdrant_knowledge import (
    COLLECTION_NAME,
    QdrantKnowledgeIndex,
    UnavailableKnowledgeIndex,
    build_qdrant_knowledge_index,
)


class FakeEmbedder:
    dimension = 3

    def __init__(self):
        self.document_calls = 0

    def embed_documents(self, texts):
        self.document_calls += 1
        return [[float(len(text)), 1.0, 0.0] for text in texts]

    def embed_query(self, text):
        return [float(len(text)), 1.0, 0.0]


class FakeBackend:
    def __init__(self):
        self.dimension = None
        self.points = []
        self.old = []
        self.operations = []
        self.search_results = []
        self.closed = False

    def ensure_collection(self, dimension):
        self.dimension = dimension

    def list_document(self, doc_id):
        return list(self.old)

    def upsert(self, points):
        self.operations.append(("upsert", [point.point_id for point in points]))
        self.points = list(points)

    def delete_ids(self, point_ids):
        self.operations.append(("delete", list(point_ids)))

    def delete_document(self, doc_id):
        return True

    def search(self, vector, limit):
        return self.search_results[:limit]

    def diagnostics(self):
        return {"backend": "fake-qdrant", "status": "ready"}

    def close(self):
        self.closed = True


def test_qdrant_index_uses_stable_chunk_payload_and_update_order():
    backend = FakeBackend()
    embedder = FakeEmbedder()
    index = QdrantKnowledgeIndex(backend, embedder)
    index.set_document_path("doc-hash", "guides/context.md")

    index.index_document(
        "doc-hash",
        "Context Guide",
        "上下文内容 " * 1_000,
    )

    assert backend.dimension == 3
    assert len(backend.points) > 1
    first = backend.points[0]
    assert first.payload["path"] == "guides/context.md"
    assert first.payload["title"] == "Context Guide"
    assert first.payload["order"] == 0
    assert first.payload["content_hash"]
    assert first.payload["chunk_id"]
    assert backend.operations[0][0] == "upsert"
    assert backend.operations[1] == ("delete", [])

    backend.old = [
        {"id": point.point_id, "payload": point.payload}
        for point in backend.points
    ]
    backend.operations.clear()
    index.index_document(
        "doc-hash",
        "Context Guide",
        "上下文内容 " * 1_000,
    )

    assert embedder.document_calls == 1
    assert backend.operations == []

    index.index_document("doc-hash", "Context Guide", "new content")

    assert [item[0] for item in backend.operations] == ["upsert", "delete"]
    assert backend.operations[1][1]


def test_semantic_search_deduplicates_document_and_keeps_best_chunk():
    backend = FakeBackend()
    index = QdrantKnowledgeIndex(backend, FakeEmbedder())
    backend.search_results = [
        {
            "score": 0.95,
            "payload": {
                "path": "guide.md",
                "title": "Guide",
                "chunk": "best chunk",
                "order": 2,
                "content_hash": "a",
            },
        },
        {
            "score": 0.90,
            "payload": {
                "path": "guide.md",
                "title": "Guide",
                "chunk": "second chunk",
                "order": 1,
                "content_hash": "a",
            },
        },
    ]

    results = index.search("same meaning", limit=5)

    assert len(results) == 1
    assert results[0]["content"] == "best chunk"
    assert results[0]["match"] == "semantic"


def test_memory_manager_rrf_marks_hybrid_and_semantic_matches(tmp_path):
    class Index:
        def search(self, query, limit=5):
            return [
                {
                    "path": "architecture.md",
                    "title": "Architecture",
                    "content": "semantic chunk",
                    "score": 0.9,
                },
                {
                    "path": "synonym.md",
                    "title": "Synonym",
                    "content": "semantic only",
                    "score": 0.8,
                },
            ]

        def diagnostics(self):
            return {"backend": "fake", "status": "ready"}

        def close(self):
            return None

    memory = MemoryManager(tmp_path / "data", knowledge_index=Index())
    (memory.knowledge_dir / "architecture.md").write_text(
        "# Architecture\nContext Engine token budget",
        encoding="utf-8",
    )
    (memory.knowledge_dir / "synonym.md").write_text(
        "# Synonym\nDifferent wording",
        encoding="utf-8",
    )

    results = memory.search_knowledge("Context Engine", limit=5)
    by_path = {item["path"]: item for item in results}

    assert by_path["architecture.md"]["match"] == "hybrid"
    assert by_path["synonym.md"]["match"] == "semantic"
    assert results[0]["path"] == "architecture.md"


def test_semantic_result_cannot_escape_authoritative_knowledge_root(tmp_path):
    class Index:
        def search(self, query, limit=5):
            return [{"path": "../secret.md", "content": "not allowed"}]

        def close(self):
            return None

    memory = MemoryManager(tmp_path / "data", knowledge_index=Index())

    assert memory.search_knowledge("anything") == []


def test_missing_optional_dependencies_fall_back_to_lexical(
    monkeypatch,
    tmp_path,
):
    def unavailable(_model_name):
        raise ModuleNotFoundError("fastembed")

    monkeypatch.setattr(
        "memory.qdrant_knowledge.FastEmbedProvider",
        unavailable,
    )
    index = build_qdrant_knowledge_index(
        Settings(
            _env_file=None,
            knowledge_vector_enabled=True,
            bigbox_memory_dir=tmp_path / "data",
        )
    )

    assert isinstance(index, UnavailableKnowledgeIndex)
    assert index.diagnostics()["status"] == "unavailable"
    assert COLLECTION_NAME == "bigbox_curated_knowledge_v1"

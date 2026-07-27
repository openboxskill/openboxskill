"""Keep curated knowledge indexing separate from conversation memory."""

from __future__ import annotations

from config.settings import Settings
from memory.knowledge_index import knowledge_doc_id
from memory.memory import MemoryManager


class FakeKnowledgeIndex:
    def __init__(self, *, fail=False):
        self.fail = fail
        self.indexed = []
        self.deleted = []
        self.closed = False

    def index_document(self, doc_id, title, content):
        if self.fail:
            raise RuntimeError("index unavailable")
        self.indexed.append((doc_id, title, content))
        return True

    def delete_document(self, doc_id):
        self.deleted.append(doc_id)
        return True

    def search(self, query, limit=5):
        return []

    def diagnostics(self):
        return {"backend": "fake", "status": "ready"}

    def close(self):
        self.closed = True


def test_curated_markdown_is_authoritative_and_index_is_derived(tmp_path):
    index = FakeKnowledgeIndex()
    memory = MemoryManager(tmp_path / "data", knowledge_index=index)

    path = memory.add_knowledge("decision.md", "# Decision\nUse option B")

    assert path.read_text(encoding="utf-8") == "# Decision\nUse option B"
    assert index.indexed == [
        (
            knowledge_doc_id("decision.md"),
            "Decision",
            "# Decision\nUse option B",
        )
    ]
    assert memory.knowledge_diagnostics() == {
        "backend": "fake",
        "status": "ready",
        "enabled": True,
    }


def test_index_failure_does_not_rollback_markdown(tmp_path):
    memory = MemoryManager(
        tmp_path / "data",
        knowledge_index=FakeKnowledgeIndex(fail=True),
    )

    path = memory.add_knowledge("source.md", "authoritative")

    assert path.is_file()
    assert path.read_text(encoding="utf-8") == "authoritative"


def test_delete_removes_markdown_then_derived_document(tmp_path):
    index = FakeKnowledgeIndex()
    memory = MemoryManager(tmp_path / "data", knowledge_index=index)
    memory.add_knowledge("delete.md", "content")

    assert memory.delete_knowledge("delete.md") is True
    assert memory.delete_knowledge("delete.md") is False
    assert index.deleted == [knowledge_doc_id("delete.md")]


def test_knowledge_doc_id_is_path_stable_and_not_content_derived():
    assert knowledge_doc_id("docs\\guide.md") == knowledge_doc_id("docs/guide.md")
    assert knowledge_doc_id("docs/guide.md") != knowledge_doc_id("docs/other.md")


def test_knowledge_index_closes_independently_from_vector_memory(tmp_path):
    class Vector:
        def shutdown(self, timeout):
            return True

    index = FakeKnowledgeIndex()
    memory = MemoryManager(
        tmp_path / "data",
        vector_memory=Vector(),
        knowledge_index=index,
    )

    assert memory.shutdown(1) is True
    assert index.closed is True


def test_knowledge_vector_flag_is_experimental_and_off_by_default():
    assert Settings(_env_file=None).knowledge_vector_enabled is False

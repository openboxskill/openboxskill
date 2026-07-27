"""Admission metrics for lexical versus hybrid curated retrieval."""

from __future__ import annotations

from evals.knowledge_runner import evaluate_knowledge, load_cases
from memory.memory import MemoryManager


def test_repository_knowledge_eval_has_ten_cases_per_category():
    cases = load_cases()

    assert len(cases) >= 20
    assert sum(item["category"] == "literal" for item in cases) >= 10
    assert sum(item["category"] == "synonym" for item in cases) >= 10


def test_hybrid_admission_requires_synonym_gain_without_literal_regression(
    tmp_path,
):
    queries = {
        "literal alpha": "alpha.md",
        "literal beta": "beta.md",
        "first concept": "alpha.md",
        "second concept": "beta.md",
    }

    class Index:
        def search(self, query, limit=5):
            path = queries.get(query)
            return (
                [
                    {
                        "path": path,
                        "title": path,
                        "content": "semantic",
                        "score": 1.0,
                    }
                ]
                if path
                else []
            )

        def close(self):
            return None

    memory = MemoryManager(tmp_path / "data", knowledge_index=Index())
    (memory.knowledge_dir / "alpha.md").write_text(
        "# Alpha\nliteral alpha",
        encoding="utf-8",
    )
    (memory.knowledge_dir / "beta.md").write_text(
        "# Beta\nliteral beta",
        encoding="utf-8",
    )
    cases = [
        {
            "id": "l1",
            "category": "literal",
            "query": "literal alpha",
            "expected_path": "alpha.md",
        },
        {
            "id": "l2",
            "category": "literal",
            "query": "literal beta",
            "expected_path": "beta.md",
        },
        {
            "id": "s1",
            "category": "synonym",
            "query": "first concept",
            "expected_path": "alpha.md",
        },
        {
            "id": "s2",
            "category": "synonym",
            "query": "second concept",
            "expected_path": "beta.md",
        },
    ]

    report = evaluate_knowledge(memory, cases)

    assert report["metrics"]["literal_lexical_recall_at_5"] == 1.0
    assert report["metrics"]["literal_hybrid_recall_at_5"] == 1.0
    assert report["metrics"]["synonym_lexical_recall_at_5"] == 0.0
    assert report["metrics"]["synonym_hybrid_recall_at_5"] == 1.0
    assert report["admitted"] is True

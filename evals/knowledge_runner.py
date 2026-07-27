"""Admission evaluation for optional curated-knowledge hybrid retrieval."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from config.settings import get_settings
from memory.memory import MemoryManager
from memory.mempalace import build_memory_manager

DEFAULT_CASES = Path(__file__).with_name("knowledge_cases.json")


def load_cases(path: str | Path = DEFAULT_CASES) -> list[dict[str, str]]:
    value = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(value, list) or len(value) < 20:
        raise ValueError("Knowledge evaluation requires at least 20 cases")
    return [dict(item) for item in value]


def evaluate_knowledge(
    memory: MemoryManager,
    cases: list[dict[str, str]],
) -> dict[str, Any]:
    """Compare lexical and fused recall@5 by query category."""
    results = []
    for case in cases:
        lexical = memory._search_knowledge_lexical(case["query"], limit=5)
        hybrid = memory.search_knowledge(case["query"], limit=5)
        expected = case["expected_path"]
        results.append(
            {
                **case,
                "lexical_paths": [str(item["path"]) for item in lexical],
                "hybrid_paths": [str(item["path"]) for item in hybrid],
                "lexical_hit": any(item["path"] == expected for item in lexical),
                "hybrid_hit": any(item["path"] == expected for item in hybrid),
            }
        )

    def recall(category: str, key: str) -> float:
        selected = [item for item in results if item["category"] == category]
        return (
            sum(bool(item[key]) for item in selected) / len(selected)
            if selected
            else 0.0
        )

    metrics = {
        "total": len(results),
        "literal_lexical_recall_at_5": recall("literal", "lexical_hit"),
        "literal_hybrid_recall_at_5": recall("literal", "hybrid_hit"),
        "synonym_lexical_recall_at_5": recall("synonym", "lexical_hit"),
        "synonym_hybrid_recall_at_5": recall("synonym", "hybrid_hit"),
    }
    admitted = (
        metrics["synonym_hybrid_recall_at_5"]
        > metrics["synonym_lexical_recall_at_5"]
        and metrics["literal_hybrid_recall_at_5"]
        >= metrics["literal_lexical_recall_at_5"] - 0.05
    )
    return {
        "schema_version": 1,
        "admitted": admitted,
        "metrics": metrics,
        "cases": results,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--cases", default=str(DEFAULT_CASES))
    parser.add_argument("--output")
    args = parser.parse_args()
    settings = get_settings()
    memory = build_memory_manager(settings)
    try:
        memory.start()
        report = evaluate_knowledge(memory, load_cases(args.cases))
        report["diagnostics"] = memory.knowledge_diagnostics()
        if (
            report["diagnostics"].get("status") != "ready"
            or not report["diagnostics"].get("enabled", False)
        ):
            report["admitted"] = False
            report["status"] = "unavailable"
        else:
            report["status"] = "complete"
    finally:
        memory.shutdown()
    rendered = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        target = Path(args.output)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(rendered, encoding="utf-8")
    print(rendered)
    return 0 if report["admitted"] else 2


if __name__ == "__main__":
    raise SystemExit(main())

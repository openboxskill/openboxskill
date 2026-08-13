"""Authoritative memory catalog supports scope and append-only management."""

from __future__ import annotations

import json

from memory.memory import MemoryManager, project_memory_scope


def add(memory: MemoryManager, marker: str, project_path=None) -> None:
    memory.add_conversation(
        f"请长期记住项目约定 {marker}，这是足够长且值得保存的具体内容。",
        "analysis",
        "knowledge_agent",
        {"status": "success", "result": f"已经记录明确约定 {marker}，后续会按此执行。"},
        thread_id=f"thread-{marker}",
        project_context={"project_path": str(project_path)} if project_path else None,
    )


def test_project_scope_prefers_source_project_for_worktree(tmp_path):
    source = tmp_path / "source"
    worktree = tmp_path / "worktree"
    scope = project_memory_scope(
        {"project_path": str(worktree), "source_project_path": str(source)}
    )

    assert scope["scope"] == "project"
    assert scope["project_path"] == str(source.resolve())
    assert scope == project_memory_scope({"project_path": str(source)})


def test_project_recall_inherits_global_but_excludes_other_projects(tmp_path):
    memory = MemoryManager(tmp_path / "data")
    project_a, project_b = tmp_path / "a", tmp_path / "b"
    add(memory, "共享标记-ALPHA", None)
    add(memory, "项目甲标记-ALPHA", project_a)
    add(memory, "项目乙标记-ALPHA", project_b)
    namespace_a = project_memory_scope({"project_path": str(project_a)})["project_id"]

    found = memory.recall("ALPHA", limit=10, namespace=f"project:{namespace_a}")
    combined = "\n".join(item["text"] for item in found)

    assert "共享标记-ALPHA" in combined
    assert "项目甲标记-ALPHA" in combined
    assert "项目乙标记-ALPHA" not in combined


def test_global_recall_does_not_read_project_memories(tmp_path):
    memory = MemoryManager(tmp_path / "data")
    add(memory, "全局约定-BETA")
    add(memory, "项目私有-BETA", tmp_path / "private")

    combined = "\n".join(item["text"] for item in memory.recall("BETA", limit=10))

    assert "全局约定-BETA" in combined
    assert "项目私有-BETA" not in combined


def test_forget_and_restore_are_append_only_and_survive_restart(tmp_path):
    root = tmp_path / "data"
    memory = MemoryManager(root)
    add(memory, "可遗忘标记-GAMMA")
    memory_id = memory.get_conversations()[0]["memory_id"]

    forgotten = memory.set_memory_status(memory_id, status="forgotten", reason="用户要求")
    restarted = MemoryManager(root)

    assert forgotten["status"] == "forgotten"
    assert restarted.recall("GAMMA") == []
    assert restarted.list_memories(status="forgotten")["items"][0]["memory_id"] == memory_id
    assert json.loads(root.joinpath("memory_events.jsonl").read_text().splitlines()[0])[
        "action"
    ] == "forget"
    assert root.joinpath("conversations.jsonl").read_text(encoding="utf-8").count("\n") == 1

    restored = restarted.set_memory_status(memory_id, status="active")
    assert restored["status"] == "active"
    assert "GAMMA" in restarted.recall("GAMMA")[0]["text"]
    assert len(root.joinpath("memory_events.jsonl").read_text(encoding="utf-8").splitlines()) == 2


def test_legacy_record_gets_deterministic_id_and_malformed_lines_are_skipped(tmp_path):
    root = tmp_path / "data"
    root.mkdir()
    legacy = {
        "timestamp": "2026-01-01T00:00:00Z",
        "user_input": "旧记忆内容足够长，需要稳定迁移标识。",
        "result": {"result": "旧回复也足够长，不应该因为升级而丢失。"},
    }
    path = root / "conversations.jsonl"
    path.write_text(json.dumps(legacy, ensure_ascii=False) + "\n{broken\n", encoding="utf-8")

    first = MemoryManager(root).get_conversations()[0]
    second = MemoryManager(root).get_conversations()[0]

    assert first["memory_id"].startswith("legacy_")
    assert first["memory_id"] == second["memory_id"]
    assert first["scope"] == "global"


def test_memory_catalog_is_bounded_searchable_and_redacted(tmp_path):
    memory = MemoryManager(tmp_path / "data")
    add(memory, "目录一-DELTA")
    memory.add_conversation(
        "请保存这个详细设置，api_key=super-secret-value 并用于之后的项目工作。",
        "analysis",
        "knowledge_agent",
        {"result": "已记录该设置并会在后续步骤中遵守这一长期约定。"},
    )

    page = memory.list_memories(limit=1, offset=0, query="DELTA")

    assert page["total"] == 1
    assert len(page["items"]) == 1
    assert "super-secret-value" not in (
        tmp_path / "data" / "conversations.jsonl"
    ).read_text(encoding="utf-8")


def test_forgotten_scope_suppresses_unerasable_sidecar_recall(tmp_path):
    class Sidecar:
        def __init__(self):
            self.searches = 0

        def search(self, query, limit=5, namespace=None):
            self.searches += 1
            return [{"text": "侧车仍保留的旧副本"}]

        def archive(self, user_input, agent, result, metadata=None):
            return None

    sidecar = Sidecar()
    memory = MemoryManager(tmp_path / "data", vector_memory=sidecar)
    add(memory, "必须遗忘-EPSILON")
    memory_id = memory.get_conversations()[0]["memory_id"]
    memory.set_memory_status(memory_id, status="forgotten")

    assert memory.recall("EPSILON", namespace="global") == []
    assert sidecar.searches == 0


def test_unchanged_jsonl_catalog_reuses_parsed_cache_and_write_invalidates_it(tmp_path):
    class CountingMemory(MemoryManager):
        reads = 0

        @staticmethod
        def _read_jsonl(path):
            CountingMemory.reads += 1
            return MemoryManager._read_jsonl(path)

    memory = CountingMemory(tmp_path / "data")
    add(memory, "缓存标记-ZETA")

    assert memory.list_memories()["total"] == 1
    first_reads = CountingMemory.reads
    assert memory.list_memories()["total"] == 1
    assert memory.recall("ZETA")[0]["memory_id"]
    assert CountingMemory.reads == first_reads

    add(memory, "第二条缓存标记-ZETA")
    assert memory.list_memories()["total"] == 2
    assert CountingMemory.reads > first_reads

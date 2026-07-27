from memory.memory import MemoryManager


def test_search_knowledge_recurses_and_ranks_phrase_match(tmp_path):
    memory = MemoryManager(tmp_path / "data")
    nested = memory.knowledge_dir / "bigbox"
    nested.mkdir()
    (nested / "architecture.md").write_text(
        "# Bigbox 当前架构\nContext Engine 使用分层上下文预算。",
        encoding="utf-8",
    )
    (memory.knowledge_dir / "other.md").write_text(
        "# 其他\n这里只提到上下文。",
        encoding="utf-8",
    )

    matches = memory.search_knowledge("Context Engine", limit=2)

    assert matches[0]["path"] == "bigbox/architecture.md"
    assert matches[0]["source"] == "curated_knowledge"
    assert matches[0]["match"] == "phrase"


def test_search_knowledge_supports_chinese_lexical_matches(tmp_path):
    memory = MemoryManager(tmp_path / "data")
    nested = memory.knowledge_dir / "operations"
    nested.mkdir()
    (nested / "memory.md").write_text(
        "# 记忆故障处理\n检查持久队列是否积压，侧车失败不得阻塞回复。",
        encoding="utf-8",
    )

    matches = memory.search_knowledge("侧车积压")

    assert matches
    assert matches[0]["path"] == "operations/memory.md"
    assert "侧车" in matches[0]["matched_terms"]


def test_search_knowledge_does_not_search_conversation_history(tmp_path):
    memory = MemoryManager(tmp_path / "data")
    memory.add_conversation(
        "只有聊天里出现的秘密词",
        "conversation",
        "manager_agent",
        {"result": "ok"},
    )

    assert memory.search_knowledge("秘密词") == []

from context.engine import ContextEngine
from context.session_store import SessionStore
from memory.memory import MemoryManager


def test_context_engine_assembles_all_available_layers(tmp_path):
    memory = MemoryManager(tmp_path / "data")
    memory.save_user_info({"name": "大盒子", "preference": "简洁"})
    memory.add_knowledge("project.md", "Bigbox context architecture")
    sessions = SessionStore(tmp_path / "data" / "sessions")
    sessions.save(
        "thread-1",
        [{"id": "1", "role": "user", "content": "讨论 context architecture"}],
        {"goal": "build context"},
    )
    engine = ContextEngine(memory, sessions, max_characters=10_000)

    bundle = engine.assemble(
        thread_id="thread-1",
        query="context architecture",
        agent="knowledge_agent",
        task_type="analysis",
    )

    assert bundle.user_profile["name"] == "大盒子"
    assert bundle.task_state["goal"] == "build context"
    assert bundle.knowledge[0]["name"] == "project.md"
    assert "近期对话" in bundle.rendered
    assert bundle.stats.used <= bundle.stats.budget


def test_context_engine_hard_limits_rendered_context(tmp_path):
    memory = MemoryManager(tmp_path / "data")
    memory.save_user_info({"large": "x" * 10_000})
    engine = ContextEngine(
        memory,
        SessionStore(tmp_path / "sessions"),
        max_characters=2_000,
    )

    bundle = engine.assemble(
        thread_id="thread-2",
        query="test",
        agent="knowledge_agent",
        task_type="analysis",
        incoming_messages=[
            {"id": "1", "role": "user", "content": "previous"},
            {"id": "2", "role": "assistant", "content": "answer"},
            {"id": "3", "role": "user", "content": "test"},
        ],
    )

    assert len(bundle.rendered) <= 2_000
    assert bundle.stats.truncated is True
    assert "previous" in bundle.rendered


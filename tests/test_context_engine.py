from context.engine import ContextEngine
from context.session_store import SessionStore
from context.tokens import TiktokenCounter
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
    engine = ContextEngine(memory, sessions, max_tokens=10_000)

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
        max_tokens=500,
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

    assert TiktokenCounter().count(bundle.rendered) <= 500
    assert bundle.stats.truncated is True
    assert "previous" in bundle.rendered
    assert bundle.stats.token_estimator == "cl100k_base"


def test_context_budget_drops_low_priority_tools_before_recent_messages(tmp_path):
    memory = MemoryManager(tmp_path / "data")
    engine = ContextEngine(
        memory,
        SessionStore(tmp_path / "sessions"),
        max_tokens=500,
        recent_message_limit=20,
        recent_item_tokens=80,
        tool_item_tokens=800,
    )

    bundle = engine.assemble(
        thread_id="priority",
        query="当前请求",
        agent="work_agent",
        task_type="coding",
        incoming_messages=[
            {"id": "1", "role": "user", "content": "必须保留的近期消息"},
            {"id": "2", "role": "assistant", "content": "近期回答"},
            {"id": "3", "role": "user", "content": "当前请求"},
        ],
        tool_results=[{"output": "低优先级工具原文" * 2_000}],
    )

    assert "必须保留的近期消息" in bundle.rendered
    assert "tool_results" in bundle.stats.dropped_layers
    assert "低优先级工具原文" not in bundle.rendered
    assert bundle.stats.used <= bundle.stats.budget


def test_thirty_round_context_stays_inside_token_budget(tmp_path):
    memory = MemoryManager(tmp_path / "data")
    sessions = SessionStore(tmp_path / "sessions")
    messages = [
        {
            "id": str(index),
            "role": "user" if index % 2 == 0 else "assistant",
            "content": f"第 {index} 条消息 " + ("上下文内容 " * 80),
        }
        for index in range(70)
    ]
    sessions.save("long-thread", messages, {"goal": "长期任务"})
    engine = ContextEngine(
        memory,
        sessions,
        max_tokens=1_200,
        recent_message_limit=70,
        recent_item_tokens=100,
    )

    bundle = engine.assemble(
        thread_id="long-thread",
        query="继续",
        agent="knowledge_agent",
        task_type="analysis",
    )

    assert bundle.stats.used <= 1_200
    assert bundle.stats.truncated is True
    assert bundle.stats.layer_tokens["recent_messages"] > 0


def test_session_summary_text_enters_context_without_revision_metadata(tmp_path):
    memory = MemoryManager(tmp_path / "data")
    sessions = SessionStore(tmp_path / "sessions")
    sessions.save("summary-context", [], {})
    assert sessions.compare_and_swap_summary(
        "summary-context",
        0,
        {
            "text": "用户决定采用方案 B",
            "covers_message_ids": ["old-1"],
            "updated_at": "now",
            "revision": 1,
        },
    )
    engine = ContextEngine(memory, sessions, max_tokens=1_000)

    bundle = engine.assemble(
        thread_id="summary-context",
        query="继续",
        agent="manager_agent",
        task_type="conversation",
    )

    assert "用户决定采用方案 B" in bundle.rendered
    assert "covers_message_ids" not in bundle.rendered
    assert bundle.stats.layers["session_summary"] == 1

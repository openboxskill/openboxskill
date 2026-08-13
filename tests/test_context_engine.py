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


def test_context_engine_renders_withdrawn_and_quoted_messages(tmp_path):
    memory = MemoryManager(tmp_path / "data")
    sessions = SessionStore(tmp_path / "sessions")
    sessions.save(
        "chat-actions",
        [
            {
                "id": "withdrawn-1",
                "role": "user",
                "content": "撤回前的敏感内容",
                "withdrawn": True,
                "withdrawn_at": "2026-07-29T01:02:03+00:00",
            },
            {
                "id": "quote-1",
                "role": "user",
                "content": "继续解释",
                "quote": {
                    "message_id": "assistant-1",
                    "snippet": "原回答摘要",
                },
            },
        ],
    )
    engine = ContextEngine(memory, sessions, max_tokens=10_000)

    bundle = engine.assemble(
        thread_id="chat-actions",
        query="继续",
        agent="knowledge_agent",
        task_type="analysis",
    )

    assert (
        "[用户在 2026-07-29T01:02:03+00:00 撤回了这条消息]"
        in bundle.rendered
    )
    assert "撤回前的敏感内容" not in bundle.rendered
    assert '[引用了: \\"原回答摘要\\"]\\n继续解释' in bundle.rendered
    assert sessions.load("chat-actions")["messages"][1]["quote"]["message_id"] == (
        "assistant-1"
    )

    current = engine.assemble(
        thread_id="chat-actions",
        query="当前问题",
        agent="knowledge_agent",
        task_type="analysis",
        incoming_messages=[
            {
                "id": "quote-current",
                "role": "user",
                "content": "当前问题",
                "quote": {
                    "message_id": "assistant-2",
                    "snippet": "当前引用摘要",
                },
            }
        ],
    )
    assert '[引用了: \\"当前引用摘要\\"]\\n当前问题' in current.rendered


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


def test_project_guidance_enters_context_with_auditable_sources(tmp_path):
    engine = ContextEngine(
        MemoryManager(tmp_path / "data"),
        SessionStore(tmp_path / "sessions"),
        max_tokens=2_000,
    )

    bundle = engine.assemble(
        thread_id="guided",
        query="修改代码",
        agent="work_agent",
        task_type="coding",
        project_guidance="### 规则 1: C:\\demo\\AGENTS.md\n先运行测试",
        project_guidance_sources=["C:\\demo\\AGENTS.md"],
    )

    assert "项目规则" in bundle.rendered
    assert "先运行测试" in bundle.rendered
    assert bundle.stats.layers["project_guidance"] == 1
    assert bundle.stats.provenance["project_guidance"] == ["C:\\demo\\AGENTS.md"]


def test_active_goal_enters_high_priority_context(tmp_path):
    engine = ContextEngine(
        MemoryManager(tmp_path / "data"),
        SessionStore(tmp_path / "sessions"),
        max_tokens=2_000,
    )
    goal = {
        "goal_id": "goal-1",
        "objective": "完成完整迁移",
        "success_criteria": ["全量测试通过"],
        "constraints": ["不扩大权限"],
        "status": "active",
    }

    bundle = engine.assemble(
        thread_id="goal-thread",
        query="继续",
        agent="work_agent",
        task_type="coding",
        goal=goal,
    )

    assert "长期目标" in bundle.rendered
    assert "完成完整迁移" in bundle.rendered
    assert bundle.stats.layers["goal"] == len(goal)

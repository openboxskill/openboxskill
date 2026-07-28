from memory.memory import MemoryManager


def test_profile_conversation_and_knowledge_apis(tmp_path):
    memory = MemoryManager(tmp_path / "data")

    assert memory.save_user_info({"name": "Bigbox"}) == {"name": "Bigbox"}
    memory.add_conversation(
        "帮我分析一下当前项目的整体架构设计是否合理，特别是在模块解耦和扩展性方面有哪些可以改进的地方",
        "analysis",
        "knowledge_agent",
        {
            "status": "success",
            "result": "项目采用分层架构，核心模块解耦良好。建议补充集成测试覆盖，并将路由逻辑从主流程中抽离为独立中间件。",
        },
    )
    memory.add_knowledge("notes.md", "Agent architecture notes")

    assert memory.get_user_info()["name"] == "Bigbox"
    assert memory.get_conversations(1)[0]["agent"] == "knowledge_agent"
    assert memory.search_knowledge("architecture")[0]["name"] == "notes.md"


def test_filler_and_test_probes_are_filtered(tmp_path):
    memory = MemoryManager(tmp_path / "data")

    # Pure acknowledgment - should be dropped
    memory.add_conversation("好的", "analysis", "knowledge_agent", {"result": "收到"})
    # Test probe - should be dropped
    memory.add_conversation(
        "只回复：速度测试成功", "analysis", "knowledge_agent", {"result": "速度测试成功"},
    )
    # Bootstrap template junk - should be dropped
    junk_result = "已由知识库Agent处理\u201cAI-startup-plan\u201d。"
    memory.add_conversation(
        "AI-startup-plan",
        "analysis",
        "knowledge_agent",
        {"result": junk_result},
    )

    assert memory.get_conversations(10) == []


def test_system_fields_are_stripped(tmp_path):
    memory = MemoryManager(tmp_path / "data")

    memory.add_conversation(
        "帮我看看这段代码的性能瓶颈在哪里，特别是数据库查询部分，最近接口响应时间明显变长了",
        "coding",
        "work_agent",
        {
            "status": "success",
            "result": "主要瓶颈在 N+1 查询，建议改用 JOIN 或批量查询，同时在热点路径上加一层缓存。",
            "route_reason": "命中关键词：代码",
            "context_stats": {"budget": 24000, "used": 500},
            "memory_hits": 0,
        },
    )

    records = memory.get_conversations(1)
    assert len(records) == 1
    result = records[0]["result"]
    assert "route_reason" not in result
    assert "context_stats" not in result
    assert "memory_hits" not in result
    assert "result" in result


def test_vector_recall_and_archive_are_connected(tmp_path):
    class FakeVectorMemory:
        def __init__(self):
            self.archived = []

        def search(self, query, limit=5, namespace=None):
            return [{"text": f"remembered: {query}"}]

        def archive(self, user_input, agent, result):
            self.archived.append((user_input, agent, result))

    vector = FakeVectorMemory()
    memory = MemoryManager(tmp_path / "data", vector_memory=vector)

    assert memory.recall("plan")[0]["text"] == "remembered: plan"
    memory.add_conversation(
        "帮我制定一个为期三个月的自媒体内容发布计划，包含选题方向、发布节奏和每篇文章的大致结构",
        "writing",
        "creative_agent",
        {
            "status": "success",
            "result": "建议按周一深度分析、周三行业快讯、周五实操复盘的节奏排布，每篇控制在两千字以内。",
        },
    )
    assert vector.archived[0][1] == "creative_agent"


def test_all_memory_persistence_boundaries_share_secret_redaction(tmp_path):
    memory = MemoryManager(tmp_path / "data")
    secret = "sk-" + "abcdefghijklmnopqrstuvwxyz123456"
    memory.save_user_info({"api_key": secret, "note": f"token={secret}"})
    memory.add_conversation(
        f"请记录项目接入方案，临时认证是 api_key={secret}，后续需要统一轮换并补充最小权限策略",
        "analysis",
        "knowledge_agent",
        {
            "result": (
                f"接入方案已整理，Authorization: Bearer {secret} 不会写入持久层；"
                "后续按环境分离认证、轮换密钥并记录审计事件。"
            )
        },
    )
    memory.add_knowledge("safe.md", f"private_key={secret}\n架构说明")

    persisted = "\n".join(
        path.read_text(encoding="utf-8")
        for path in (tmp_path / "data").parent.rglob("*")
        if path.is_file()
    )
    assert secret not in persisted
    assert "[REDACTED]" in persisted

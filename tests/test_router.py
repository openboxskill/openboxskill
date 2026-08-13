import pytest

from core.router import AgentRouter
from core.routing import FollowUpPolicy, RouteDecision


@pytest.mark.parametrize(
    ("input_text", "task_type", "agent"),
    [
        ("你好，今天怎么样？", "conversation", "manager_agent"),
        ("随便聊聊", "conversation", "manager_agent"),
        ("帮我研究向量数据库", "research", "knowledge_agent"),
        ("写一个Python程序", "coding", "work_agent"),
        ("写一份创业计划", "writing", "creative_agent"),
        ("分析项目风险", "analysis", "knowledge_agent"),
        ("用n8n实现自动化", "automation", "work_agent"),
    ],
)
def test_router_selects_specialist(input_text, task_type, agent):
    decision = AgentRouter().route(input_text)
    assert decision.task_type == task_type
    assert decision.agent_name == agent


def test_router_defaults_unclassified_input_to_manager():
    decision = AgentRouter().route("我刚刚到家")

    assert decision.task_type == "conversation"
    assert decision.agent_name == "manager_agent"
    assert decision.reason == "普通对话，由知知直接回应"


@pytest.mark.parametrize(
    "input_text",
    [
        "按照这篇文章调整一下我们的对话的AI味，还有各种输出文字都要注意",
        "把最终版替换进 soul.md 并落盘",
        "更新系统提示词，让以后所有输出遵守这套规则",
        "接入 MCP 服务",
    ],
)
def test_persistent_behavior_changes_route_to_work_agent(input_text):
    decision = AgentRouter().route(input_text)

    assert decision.task_type == "coding"
    assert decision.agent_name == "work_agent"
    assert decision.reason.startswith("动作意图护栏：")


def test_permission_diagnostics_route_to_work_agent():
    decision = AgentRouter().route("你是主agent，你都没有写权限？")

    assert decision.task_type == "coding"
    assert decision.agent_name == "work_agent"


def test_upgrade_risk_analysis_remains_read_only_analysis():
    decision = AgentRouter().route("分析 MCP v2 的升级风险")

    assert decision.task_type == "analysis"
    assert decision.agent_name == "knowledge_agent"


@pytest.mark.parametrize("input_text", ["写完了吗", "帮我写个备注", "这篇文章看完了吗"])
def test_broad_writing_words_do_not_trigger_creative_agent(input_text):
    decision = AgentRouter().route(input_text)

    assert decision.task_type == "conversation"
    assert decision.agent_name == "manager_agent"


def test_current_message_does_not_match_keywords_from_history():
    decision = AgentRouter().route_with_context(
        "我刚刚到家",
        [
            {"role": "user", "content": "帮我写一篇文章"},
            {"role": "assistant", "content": "文章已经完成"},
        ],
    )

    assert decision.task_type == "conversation"
    assert decision.agent_name == "manager_agent"


def test_explicit_follow_up_inherits_only_the_latest_prior_user_intent():
    decision = AgentRouter().route_with_context(
        "继续",
        [
            {"role": "user", "content": "分析旧项目风险"},
            {"role": "assistant", "content": "旧项目分析完成"},
            {"role": "user", "content": "帮我写一篇文章"},
            {"role": "assistant", "content": "这是初稿"},
        ],
    )

    assert decision.task_type == "writing"
    assert decision.agent_name == "creative_agent"
    assert decision.reason.startswith("跟进最近用户意图：")


def test_english_follow_up_inherits_recent_intent():
    decision = AgentRouter(
        follow_up_policy=FollowUpPolicy(locales=("zh-CN", "en")),
    ).route_with_context(
        "continue",
        [{"role": "user", "content": "帮我研究向量数据库"}],
    )

    assert decision.task_type == "research"
    assert decision.agent_name == "knowledge_agent"


def test_custom_follow_up_marker_is_configurable():
    decision = AgentRouter(
        follow_up_policy=FollowUpPolicy(
            locales=(),
            extra_markers=("照旧办理",),
        ),
    ).route_with_context(
        "照旧办理",
        [{"role": "user", "content": "写一份创业计划"}],
    )

    assert decision.task_type == "writing"
    assert isinstance(decision, RouteDecision)

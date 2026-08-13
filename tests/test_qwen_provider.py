from types import SimpleNamespace

from agents.creative_agent import CreativeAgent
from agents.manager_agent import ManagerAgent
from config.settings import Settings
from core import agent as agent_module


def test_qwen_is_preferred_in_auto_mode():
    settings = Settings(
        _env_file=None,
        llm_provider="auto",
        qwen_api_key="test-qwen-key",
        openai_api_key="test-openai-key",
    )

    assert settings.active_provider == "qwen"


def test_auto_builds_qwen_then_openai_operational_candidates(monkeypatch):
    built = []

    def fake_chat_openai(**kwargs):
        model = SimpleNamespace(configuration=kwargs)
        built.append(model)
        return model

    monkeypatch.setattr(agent_module, "ChatOpenAI", fake_chat_openai)
    settings = Settings(
        _env_file=None,
        llm_provider="auto",
        qwen_api_key="qwen-key",
        openai_api_key="openai-key",
    )

    candidates = agent_module.create_chat_model_candidates(settings)

    assert [provider for provider, _model in candidates] == ["qwen", "openai"]
    assert built[0].configuration["base_url"].endswith("/compatible-mode/v1")
    assert "base_url" not in built[1].configuration


def test_explicit_qwen_mode_does_not_cross_to_openai(monkeypatch):
    monkeypatch.setattr(agent_module, "ChatOpenAI", lambda **kwargs: kwargs)
    settings = Settings(
        _env_file=None,
        llm_provider="qwen",
        qwen_api_key="qwen-key",
        openai_api_key="openai-key",
    )

    assert [
        provider for provider, _model in agent_module.create_chat_model_candidates(settings)
    ] == ["qwen"]


def test_qwen_model_uses_token_plan_endpoint(monkeypatch):
    captured = {}

    def fake_chat_openai(**kwargs):
        captured.update(kwargs)
        return object()

    monkeypatch.setattr(agent_module, "ChatOpenAI", fake_chat_openai)
    settings = Settings(
        _env_file=None,
        llm_provider="qwen",
        qwen_api_key="test-key",
        qwen_model="qwen3.8-max",
    )

    model = agent_module.create_chat_model(settings)

    assert model is not None
    assert captured["model"] == "qwen3.8-max"
    assert captured["base_url"].endswith("/compatible-mode/v1")
    assert captured["extra_body"]["enable_thinking"] is True
    assert captured["extra_body"]["reasoning_effort"] == "medium"


def test_qwen_fast_model_uses_decision_model_without_thinking(monkeypatch):
    captured = {}

    monkeypatch.setattr(
        agent_module,
        "ChatOpenAI",
        lambda **kwargs: captured.update(kwargs) or object(),
    )
    settings = Settings(
        _env_file=None,
        llm_provider="qwen",
        qwen_api_key="test-key",
        qwen_decision_model="qwen3.6-flash",
    )

    assert agent_module.create_fast_chat_model(settings) is not None
    assert captured["model"] == "qwen3.6-flash"
    assert captured["extra_body"] == {"enable_thinking": False}


def test_installed_chat_openai_accepts_qwen_configuration():
    settings = Settings(
        _env_file=None,
        llm_provider="qwen",
        qwen_api_key="test-key-not-used-for-network",
    )

    model = agent_module.create_chat_model(settings)

    assert model is not None
    assert model.model_name == "qwen3.8-max"
    assert str(model.openai_api_base).endswith("/compatible-mode/v1")


def test_manager_acknowledges_without_a_second_model_call():
    class FakeModel:
        def __init__(self):
            self.messages = None

        def invoke(self, messages):
            self.messages = messages
            return SimpleNamespace(content="已分析目标和约束")

    model = FakeModel()
    manager = ManagerAgent(model=model, model_provider="qwen")

    result = manager.receive("制定创业计划")

    assert model.messages is None
    assert result["status"] == "accepted"
    assert result["mode"] == "qwen"
    assert "需求已接收" in result["result"]


def test_reasoning_blocks_are_not_exposed_to_user():
    content = [
        {"type": "reasoning", "text": "内部推理，不应显示"},
        {"type": "text", "text": "这是最终答案"},
        {"type": "output_text", "text": "这是补充内容"},
    ]

    assert agent_module.extract_text_content(content) == "这是最终答案\n这是补充内容"


def test_agent_requests_a_natural_non_template_response():
    class FakeModel:
        def __init__(self):
            self.messages = None

        def invoke(self, messages):
            self.messages = messages
            return SimpleNamespace(content="直接回答")

    model = FakeModel()
    agent = CreativeAgent(model=model, model_provider="qwen")
    agent.run("写一句产品介绍", "writing")

    assert "不要用“好的”" in model.messages[0].content
    assert "结构和篇幅由内容决定" in model.messages[1].content
    assert "分步骤的结果" not in model.messages[1].content


def test_agent_receives_recent_conversation_context():
    class FakeModel:
        def __init__(self):
            self.messages = None

        def invoke(self, messages):
            self.messages = messages
            return SimpleNamespace(content="接着上一轮回答", tool_calls=[])

    model = FakeModel()
    agent = CreativeAgent(model=model, model_provider="qwen")
    agent.run(
        "继续",
        "writing",
        recent_context=[
            {"role": "user", "content": "写一个品牌故事"},
            {"role": "assistant", "content": "故事第一版"},
        ],
    )

    prompt = model.messages[1].content
    assert "user: 写一个品牌故事" in prompt
    assert "assistant: 故事第一版" in prompt


def test_agent_executes_with_selected_fast_model():
    class Model:
        def __init__(self, content):
            self.content = content
            self.calls = 0

        async def ainvoke(self, _messages):
            self.calls += 1
            return SimpleNamespace(
                content=self.content,
                tool_calls=[],
                response_metadata={},
                usage_metadata={},
            )

    primary = Model("primary")
    fast = Model("fast")
    agent = CreativeAgent(model=primary, model_provider="qwen")
    agent.fast_model = fast

    result = agent.run(
        "写一句话",
        "writing",
        model_selection={
            "tier": "fast",
            "model": "qwen3.6-flash",
            "reason_code": "balanced_eligible",
        },
    )

    assert result["result"] == "fast"
    assert result["model_selection"]["tier"] == "fast"
    assert fast.calls == 1
    assert primary.calls == 0

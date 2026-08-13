from agents.creative_agent import CreativeAgent
from agents.knowledge_agent import KnowledgeAgent
from agents.manager_agent import ManagerAgent
from agents.work_agent import WorkAgent
from core.prompts import load_agent_prompt


def test_prompt_loader_maps_manager_to_soul(tmp_path):
    (tmp_path / "soul.md").write_text("知知的测试人格", encoding="utf-8")

    assert (
        load_agent_prompt("manager_agent", "fallback", prompt_root=tmp_path)
        == "知知的测试人格"
    )


def test_prompt_loader_maps_specialist_to_agent_markdown(tmp_path):
    (tmp_path / "knowledge_agent.md").write_text("研究人格已生效", encoding="utf-8")

    assert (
        load_agent_prompt("knowledge_agent", "fallback", prompt_root=tmp_path)
        == "研究人格已生效"
    )


def test_prompt_loader_uses_fallback_for_missing_or_empty_file(tmp_path):
    (tmp_path / "work_agent.md").write_text("  \n", encoding="utf-8")

    assert load_agent_prompt("work_agent", "内置规则", prompt_root=tmp_path) == "内置规则"


def test_all_agents_load_their_runtime_markdown(monkeypatch, tmp_path):
    prompts = {
        "soul.md": "manager-runtime-prompt",
        "knowledge_agent.md": "knowledge-runtime-prompt",
        "work_agent.md": "work-runtime-prompt",
        "creative_agent.md": "creative-runtime-prompt",
    }
    for filename, content in prompts.items():
        (tmp_path / filename).write_text(content, encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    assert ManagerAgent().system_prompt == prompts["soul.md"]
    assert KnowledgeAgent().system_prompt == prompts["knowledge_agent.md"]
    assert WorkAgent().system_prompt == prompts["work_agent.md"]
    assert CreativeAgent().system_prompt == prompts["creative_agent.md"]


def test_runtime_manager_prompt_allows_direct_execution_when_tools_are_bound():
    prompt = ManagerAgent().system_prompt

    assert "主 Agent 不执行具体产出工作" not in prompt
    assert "执行归属为 Manager 时，必须直接完成具体产出" in prompt
    assert "不能声称自己只有读取权限" in prompt

from types import SimpleNamespace

from langchain_core.tools import StructuredTool

from agents.knowledge_agent import KnowledgeAgent
from core.interaction_evidence import InteractionEvidenceStore
from tools.interaction import (
    InteractionSpec,
    get_interaction_spec,
    infer_interaction_spec,
    set_interaction_spec,
)
from tools.risk import ToolRisk, set_tool_risk


def _tool(name, function, spec, risk):
    tool = StructuredTool.from_function(function, name=name)
    set_tool_risk(tool, risk)
    return set_interaction_spec(tool, spec)


def test_interaction_metadata_inference_is_conservative():
    assert infer_interaction_spec("browser_snapshot") == InteractionSpec(
        "browser", "observe", "browser_snapshot"
    )
    assert infer_interaction_spec("browser_navigate") == InteractionSpec(
        "browser", "navigate", "browser_navigate"
    )
    assert infer_interaction_spec("computer_type") == InteractionSpec(
        "computer", "act", "computer_type", True
    )
    assert infer_interaction_spec("database_query") is None


def test_store_links_same_run_observation_without_retaining_raw_content(tmp_path):
    store = InteractionEvidenceStore(tmp_path / "interactions.sqlite")
    observation = store.record(
        run_id="run-1",
        tool_call_id="observe-1",
        tool_name="browser_snapshot",
        spec=InteractionSpec("browser", "observe", "snapshot"),
        arguments={"url": "https://example.com/private"},
        result={"output": "private page marker"},
        success=True,
        approval="not_required",
        action_id=None,
        observation_id_before=None,
    )

    assert store.latest_observation("run-1", "browser")["evidence_id"] == observation[
        "evidence_id"
    ]
    assert store.latest_observation("other-run", "browser") is None
    assert "private page marker" not in str(store.list(run_id="run-1"))
    assert "example.com/private" not in str(store.list(run_id="run-1"))
    store.close()


def test_agent_blocks_action_before_observation_and_records_failed_receipt(tmp_path):
    class BoundModel:
        def __init__(self):
            self.calls = 0

        def invoke(self, _messages):
            self.calls += 1
            if self.calls == 1:
                return SimpleNamespace(
                    content="",
                    tool_calls=[
                        {"id": "click-1", "name": "browser_click", "args": {"id": "go"}}
                    ],
                )
            return SimpleNamespace(content="blocked safely", tool_calls=[])

    class Model:
        def __init__(self):
            self.bound = BoundModel()

        def bind_tools(self, _tools):
            return self.bound

    def click(id: str) -> str:
        """Click one element."""
        raise AssertionError(f"must not execute {id}")

    tool = _tool(
        "browser_click",
        click,
        InteractionSpec("browser", "act", "click"),
        ToolRisk("execute", "click browser", "never", external_side_effect=True),
    )
    store = InteractionEvidenceStore(tmp_path / "interactions.sqlite")
    agent = KnowledgeAgent(Model(), "qwen", tools=[tool])
    agent.interaction_evidence = store

    result = agent.run("浏览器点击 go", "coding", run_id="run-blocked")

    trace = result["tool_trace"][0]
    assert trace["policy_decision"] == "interaction_observation_required"
    assert trace["success"] is False
    receipts = store.list(run_id="run-blocked")
    assert receipts[0]["status"] == "failed"
    assert receipts[0]["observation_id_before"] is None
    store.close()


def test_agent_links_observation_to_later_action(tmp_path):
    class BoundModel:
        def __init__(self):
            self.calls = 0

        def invoke(self, _messages):
            self.calls += 1
            calls = {
                1: [{"id": "observe", "name": "browser_snapshot", "args": {}}],
                2: [{"id": "click", "name": "browser_click", "args": {"id": "go"}}],
            }
            return SimpleNamespace(
                content="done" if self.calls > 2 else "",
                tool_calls=calls.get(self.calls, []),
            )

    class Model:
        def __init__(self):
            self.bound = BoundModel()

        def bind_tools(self, _tools):
            return self.bound

    def snapshot() -> str:
        """Observe the page."""
        return "page state"

    def click(id: str) -> str:
        """Click one element."""
        return f"clicked {id}"

    observe = _tool(
        "browser_snapshot",
        snapshot,
        InteractionSpec("browser", "observe", "snapshot"),
        ToolRisk("read", "observe browser", "never"),
    )
    act = _tool(
        "browser_click",
        click,
        InteractionSpec("browser", "act", "click"),
        ToolRisk("execute", "click browser", "never", external_side_effect=True),
    )
    store = InteractionEvidenceStore(tmp_path / "interactions.sqlite")
    agent = KnowledgeAgent(Model(), "qwen", tools=[observe, act])
    agent.interaction_evidence = store

    result = agent.run("浏览器截图然后点击", "coding", run_id="run-linked")

    receipts = store.list(run_id="run-linked")
    assert [item["kind"] for item in receipts] == ["observe", "act"]
    assert receipts[1]["observation_id_before"] == receipts[0]["evidence_id"]
    assert result["tool_trace"][1]["observation_id_before"] == receipts[0]["evidence_id"]
    assert get_interaction_spec(act).kind == "act"
    store.close()

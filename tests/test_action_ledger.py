from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

from langchain_core.tools import StructuredTool

from agents.knowledge_agent import KnowledgeAgent
from core.action_ledger import ActionLedger
from tools.risk import ToolRisk, set_tool_risk


def test_ledger_lifecycle_and_interrupted_reconciliation(tmp_path):
    ledger = ActionLedger(tmp_path / "actions.sqlite")
    prepared = ledger.prepare(
        run_id="run-1",
        tool_call_id="call-1",
        tool_name="write_workspace_file",
        arguments={"path": "result.txt", "content": "ok"},
        risk_level="write",
        effect_type="write",
        grant={"grant_id": "grant-1"},
    )

    assert prepared["status"] == "prepared"
    assert ledger.start(prepared["action_id"]) is True
    assert ledger.reconcile_interrupted() == 1
    assert ledger.get(prepared["action_id"])["status"] == "unknown"
    assert ledger.start(prepared["action_id"]) is False
    ledger.close()


def test_multiple_runtime_connections_reuse_wal_without_exclusive_reset(tmp_path):
    path = tmp_path / "actions.sqlite"
    first = ActionLedger(path)
    second = ActionLedger(path)

    assert first._require_connection().execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert second._require_connection().execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    second.close()
    first.close()


def test_real_process_restart_does_not_repeat_succeeded_side_effect(tmp_path):
    database = tmp_path / "actions.sqlite"
    counter = tmp_path / "counter.json"
    script = tmp_path / "ledger_worker.py"
    script.write_text(
        """
import json
import os
import sys
from pathlib import Path
from core.action_ledger import ActionLedger

database, counter, phase = map(Path, sys.argv[1:])
ledger = ActionLedger(database)
record = ledger.prepare(
    run_id="stable-run",
    tool_call_id="stable-call",
    tool_name="external_side_effect",
    arguments={"target": "one"},
    risk_level="execute",
    effect_type="external",
    grant={"grant_id": "stable-grant"},
)
if record["status"] == "succeeded":
    print(json.dumps({"replayed": False, "status": record["status"]}))
    raise SystemExit(0)
if not ledger.start(record["action_id"]):
    raise SystemExit(2)
value = json.loads(counter.read_text()) if counter.exists() else 0
counter.write_text(json.dumps(value + 1))
ledger.succeed(record["action_id"], {"success": True, "side_effect_id": "effect-1"})
if phase.name == "crash":
    os._exit(91)
print(json.dumps({"replayed": True, "status": "succeeded"}))
""".strip(),
        encoding="utf-8",
    )
    environment = {
        **os.environ,
        "PYTHONPATH": str(Path(__file__).resolve().parents[1]),
    }

    first = subprocess.run(
        [sys.executable, str(script), str(database), str(counter), "crash"],
        check=False,
        capture_output=True,
        text=True,
        env=environment,
    )
    second = subprocess.run(
        [sys.executable, str(script), str(database), str(counter), "restart"],
        check=False,
        capture_output=True,
        text=True,
        env=environment,
    )

    assert first.returncode == 91
    assert second.returncode == 0
    assert json.loads(second.stdout) == {"replayed": False, "status": "succeeded"}
    assert json.loads(counter.read_text(encoding="utf-8")) == 1


def test_agent_runtime_deduplicates_repeated_provider_tool_call(tmp_path):
    effects = []

    def write_value(value: str) -> dict:
        """Write one observable value."""
        effects.append(value)
        return {
            "success": True,
            "output": value,
            "changed_paths": ["value.txt"],
        }

    tool = set_tool_risk(
        StructuredTool.from_function(write_value),
        ToolRisk("write", "写入测试值", "never"),
    )

    class Model:
        def __init__(self):
            self.calls = 0

        def bind_tools(self, _tools):
            return self

        def invoke(self, _messages):
            self.calls += 1
            if self.calls <= 2:
                return SimpleNamespace(
                    content="",
                    tool_calls=[
                        {
                            "id": "stable-provider-call",
                            "name": "write_value",
                            "args": {"value": "once"},
                        }
                    ],
                )
            return SimpleNamespace(content="done", tool_calls=[])

    ledger = ActionLedger(tmp_path / "actions.sqlite")
    agent = KnowledgeAgent(Model(), "qwen", tools=[tool])
    agent.action_ledger = ledger

    result = agent.run("修改测试值", "coding", run_id="stable-run")

    assert effects == ["once"]
    assert [item["policy_decision"] for item in result["tool_trace"]] == [
        "granted",
        "deduplicated_succeeded",
    ]
    assert result["tool_trace"][1]["success"] is True
    ledger.close()

"""Exercise the in-process approval broker and BaseAgent execution gate."""

from __future__ import annotations

import threading
import time
from types import SimpleNamespace

from langchain_core.tools import StructuredTool

from agents.knowledge_agent import KnowledgeAgent
from core.approval import ApprovalBroker, ApprovalRequest, make_arguments_preview
from tools.risk import ToolRisk, set_tool_risk


class _ToolCallingModel:
    def __init__(self, calls):
        self.calls = list(calls)
        self.invocations = 0

    def bind_tools(self, _tools):
        return self

    def invoke(self, _messages):
        self.invocations += 1
        if self.calls:
            return SimpleNamespace(content="", tool_calls=[self.calls.pop(0)])
        return SimpleNamespace(content="done", tool_calls=[])


def _request(
    approval_id: str = "approval-1",
    *,
    run_id: str = "run-1",
) -> ApprovalRequest:
    now = time.time()
    return ApprovalRequest(
        approval_id=approval_id,
        run_id=run_id,
        tool_call_id="tool-call-1",
        tool_name="write_value",
        risk_level="write",
        summary="写入测试值",
        arguments_preview={"value": "changed"},
        created_at=now,
        expires_at=now + 1,
    )


def _run_tool_call(
    *,
    risk: ToolRisk | None = None,
    broker: ApprovalBroker | None,
    progress_callback=None,
    calls=None,
):
    executed: list[str] = []

    def write_value(value: str) -> str:
        """Record a value as a visible side effect."""
        executed.append(value)
        return value

    tool = StructuredTool.from_function(write_value)
    if risk is not None:
        set_tool_risk(tool, risk)
    model = _ToolCallingModel(
        calls
        or [
            {
                "id": "provider-call-1",
                "name": "write_value",
                "args": {"value": "changed"},
            }
        ]
    )
    result = KnowledgeAgent(model, "qwen", tools=[tool]).run(
        "修改测试值",
        "coding",
        run_id="run-1",
        approval_broker=broker,
        progress_callback=progress_callback,
    )
    return result, executed


def test_approved_tool_executes_once():
    broker = ApprovalBroker(timeout_seconds=1)
    events = []

    def approve(event):
        events.append(event)
        if event["type"] == "approval_required":
            assert broker.resolve(event["approval_id"], True)

    result, executed = _run_tool_call(
        risk=ToolRisk("write", "写入测试值", "always"),
        broker=broker,
        progress_callback=approve,
    )

    assert executed == ["changed"]
    assert result["tool_trace"][0]["approval"] == "approved"
    assert [event["type"] for event in events] == [
        "tool_started",
        "approval_required",
        "approval_resolved",
        "tool_finished",
    ]


def test_denied_tool_does_not_execute():
    broker = ApprovalBroker(timeout_seconds=1)

    def deny(event):
        if event["type"] == "approval_required":
            broker.resolve(event["approval_id"], False)

    result, executed = _run_tool_call(
        risk=ToolRisk("write", "写入测试值", "always"),
        broker=broker,
        progress_callback=deny,
    )

    assert executed == []
    assert result["tool_trace"][0]["approval"] == "denied"
    assert "denied" in result["tool_trace"][0]["summary"]


def test_timeout_does_not_execute():
    result, executed = _run_tool_call(
        risk=ToolRisk("write", "写入测试值", "always"),
        broker=ApprovalBroker(timeout_seconds=0.01),
    )

    assert executed == []
    assert result["tool_trace"][0]["approval"] == "timeout"


def test_cancel_run_wakes_waiter():
    broker = ApprovalBroker(timeout_seconds=5)
    decisions = []
    thread = threading.Thread(
        target=lambda: decisions.append(broker.request(_request())),
    )
    thread.start()
    deadline = time.monotonic() + 1
    while not broker.pending() and time.monotonic() < deadline:
        time.sleep(0.005)

    assert broker.cancel_run("run-1") == 1
    thread.join(timeout=1)

    assert not thread.is_alive()
    assert decisions == ["cancelled"]


def test_repeated_resolve_keeps_first_decision():
    broker = ApprovalBroker(timeout_seconds=1)
    request = _request()

    def approve(event):
        broker.resolve(event["approval_id"], True)
        assert broker.resolve(event["approval_id"], False)

    assert broker.request(request, notify=approve) == "approved"
    assert broker.request(request) == "approved"
    assert broker.resolve("missing", True) is False


def test_notify_failure_cannot_bypass_or_break_gate():
    broker = ApprovalBroker(timeout_seconds=0.01)

    def broken_notify(_event):
        raise RuntimeError("observer failed")

    assert broker.request(_request(), notify=broken_notify) == "timeout"


def test_argument_change_creates_new_approval():
    broker = ApprovalBroker(timeout_seconds=1)
    approval_ids = []

    def approve(event):
        if event["type"] == "approval_required":
            approval_ids.append(event["approval_id"])
            broker.resolve(event["approval_id"], True)

    result, executed = _run_tool_call(
        risk=ToolRisk("write", "写入测试值", "always"),
        broker=broker,
        progress_callback=approve,
        calls=[
            {
                "id": "same-provider-id",
                "name": "write_value",
                "args": {"value": "first"},
            },
            {
                "id": "same-provider-id",
                "name": "write_value",
                "args": {"value": "second"},
            },
        ],
    )

    assert executed == ["first", "second"]
    assert len(set(approval_ids)) == 2
    assert len(result["tool_trace"]) == 2


def test_same_tool_call_and_arguments_reuse_approval():
    broker = ApprovalBroker(timeout_seconds=1)
    approval_ids = []

    def approve(event):
        if event["type"] == "approval_required":
            approval_ids.append(event["approval_id"])
            broker.resolve(event["approval_id"], True)

    _result, executed = _run_tool_call(
        risk=ToolRisk("write", "写入测试值", "always"),
        broker=broker,
        progress_callback=approve,
        calls=[
            {
                "id": "retried-provider-id",
                "name": "write_value",
                "args": {"value": "same"},
            },
            {
                "id": "retried-provider-id",
                "name": "write_value",
                "args": {"value": "same"},
            },
        ],
    )

    assert executed == ["same", "same"]
    assert len(approval_ids) == 1


def test_secret_preview_is_recursive_and_bounded():
    preview = make_arguments_preview(
        {
            "api_key": "top-secret",
            "payload": {
                "token": "nested-secret",
                "message": "Authorization: Bearer abcdefghijklmnop",
            },
            "long": "x" * 500,
        }
    )

    assert preview["api_key"] == "[REDACTED]"
    assert "nested-secret" not in preview["payload"]
    assert "abcdefghijklmnop" not in preview["payload"]
    assert len(preview["long"]) == 200


def test_read_tool_bypasses_broker():
    broker = ApprovalBroker(timeout_seconds=0.01)
    events = []
    result, executed = _run_tool_call(
        risk=ToolRisk("read", "读取测试值", "never"),
        broker=broker,
        progress_callback=events.append,
    )

    assert executed == ["changed"]
    assert result["tool_trace"][0]["approval"] == "not_required"
    assert not any(event["type"] == "approval_required" for event in events)


def test_unknown_tool_is_denied_by_grant_before_approval():
    broker = ApprovalBroker(timeout_seconds=1)
    events = []
    model = _ToolCallingModel(
        [
            {
                "id": "unknown-1",
                "name": "missing_tool",
                "args": {"api_key": "must-not-leak"},
            }
        ]
    )

    def approve(event):
        events.append(event)
        if event["type"] == "approval_required":
            broker.resolve(event["approval_id"], True)

    result = KnowledgeAgent(model, "qwen", tools=[]).run(
        "调用未知工具",
        "coding",
        run_id="run-unknown",
        approval_broker=broker,
        progress_callback=approve,
    )

    assert not any(event["type"] == "approval_required" for event in events)
    assert result["tool_trace"][0]["risk_level"] == "execute"
    assert result["tool_trace"][0]["success"] is False
    assert result["tool_trace"][0]["policy_decision"] == "tool_not_granted"
    assert "must-not-leak" not in result["tool_trace"][0]["summary"]


def test_conditional_tool_without_broker_is_denied():
    result, executed = _run_tool_call(
        risk=ToolRisk("write", "条件写入", "conditional"),
        broker=None,
    )

    assert executed == []
    assert result["tool_trace"][0]["approval"] == "denied"


def test_auto_deny_mode_never_waits():
    broker = ApprovalBroker(timeout_seconds=30, mode="auto_deny")
    started = time.monotonic()

    assert broker.request(_request()) == "denied"
    assert time.monotonic() - started < 0.5


def test_shutdown_wakes_all_waiters_and_rejects_future_requests():
    broker = ApprovalBroker(timeout_seconds=5)
    decisions = []
    threads = [
        threading.Thread(
            target=lambda request=item: decisions.append(
                broker.request(request)
            ),
        )
        for item in (
            _request("approval-1"),
            _request("approval-2"),
        )
    ]
    for thread in threads:
        thread.start()
    deadline = time.monotonic() + 1
    while len(broker.pending()) < 2 and time.monotonic() < deadline:
        time.sleep(0.005)

    assert broker.shutdown() == 2
    for thread in threads:
        thread.join(timeout=1)
        assert not thread.is_alive()

    assert decisions == ["cancelled", "cancelled"]
    assert broker.request(_request("approval-3")) == "cancelled"


def test_timeout_record_can_be_pruned():
    broker = ApprovalBroker(timeout_seconds=0.01)

    assert broker.request(_request()) == "timeout"
    assert broker.pending() == []
    assert broker.prune(older_than_seconds=0) == 1
    assert broker.resolve("approval-1", True) is False

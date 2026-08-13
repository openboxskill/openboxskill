"""Live approval chain: local broker denial escalates to organization approval."""

from __future__ import annotations

import threading
import time
from base64 import b64encode
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from langchain_core.tools import StructuredTool

from agents.knowledge_agent import KnowledgeAgent
from capabilities.org_approvals import (
    OrgApprovalError,
    OrgApprovalGate,
    OrgApprovalService,
    sign_approval_response,
)
from capabilities.org_policy import OrgPolicyStore, sign_policy_package
from core.approval import ApprovalBroker
from mobile.connector.bigbox_adapter import BigboxAdapter
from tools.risk import ToolRisk, set_tool_risk

NOW = datetime.now(UTC)


def _keypair():
    private = Ed25519PrivateKey.generate()
    public = b64encode(
        private.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    ).decode("ascii")
    return private, public


def _live_setup(
    tmp_path,
    *,
    offline="auto_deny",
    risk_levels=("write",),
    tools=("write_value",),
    broker_mode="gate",
    with_policy=True,
    project_keys=(),
):
    org_private, org_public = _keypair()
    approver_private, approver_public = _keypair()
    store = OrgPolicyStore(tmp_path / "org.sqlite")
    store.add_key("acme", org_public)
    if with_policy:
        envelope = sign_policy_package(
            {
                "org_id": "acme",
                "revision": 1,
                "not_before": (NOW - timedelta(days=1)).isoformat(),
                "not_after": (NOW + timedelta(days=30)).isoformat(),
                "selectors": {"host_ids": [], "project_keys": list(project_keys)},
                "policy": {"max_command_mode": "controlled"},
                "approvals": {
                    "offline": offline,
                    "risk_levels": list(risk_levels),
                    "tools": list(tools),
                    "approvers": [
                        {"approver_id": "ops-1", "public_key": approver_public}
                    ],
                },
            },
            org_private,
        )
        assert store.import_envelope(envelope)["status"] == "applied"
    service = OrgApprovalService(tmp_path / "org.sqlite", store)
    gate = OrgApprovalGate(service, poll_interval=0.005)
    broker = ApprovalBroker(timeout_seconds=2, mode=broker_mode, org_gate=gate)
    return broker, service, approver_private


def _run_tool_call(broker, progress_callback=None):
    executed: list[str] = []

    def write_value(value: str) -> str:
        """Record a value as a visible side effect."""
        executed.append(value)
        return value

    tool = StructuredTool.from_function(write_value)
    set_tool_risk(tool, ToolRisk("write", "写入测试值", "always"))

    class _Model:
        def __init__(self):
            self.calls = [
                {"id": "call-1", "name": "write_value", "args": {"value": "changed"}}
            ]

        def bind_tools(self, _tools):
            return self

        def invoke(self, _messages):
            if self.calls:
                return SimpleNamespace(content="", tool_calls=[self.calls.pop(0)])
            return SimpleNamespace(content="done", tool_calls=[])

    result = KnowledgeAgent(_Model(), "qwen", tools=[tool]).run(
        "修改测试值",
        "coding",
        run_id="run-1",
        approval_broker=broker,
        progress_callback=progress_callback,
    )
    return result, executed


def _respond_pending(service, approver_private, *, decision="approved", **submit_kwargs):
    """Wait for the live chain to publish a request, then sign a response."""
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        pending = service.pending()
        if pending:
            request = pending[0]
            envelope = sign_approval_response(
                {
                    "request_hash": request["request_hash"],
                    "nonce": request["nonce"],
                    "approver_id": "ops-1",
                    "decision": decision,
                },
                approver_private,
            )
            service.submit_response(request["request_id"], envelope, **submit_kwargs)
            return request
        time.sleep(0.005)
    raise AssertionError("live chain never created an organization approval request")


def _deny_locally(broker):
    def deny(event):
        if event["type"] == "approval_required":
            broker.resolve(event["approval_id"], False)

    return deny


def test_org_approval_executes_after_local_denial(tmp_path):
    broker, service, approver_private = _live_setup(tmp_path)
    responder = threading.Thread(
        target=_respond_pending, args=(service, approver_private)
    )
    responder.start()

    result, executed = _run_tool_call(broker, progress_callback=_deny_locally(broker))
    responder.join(timeout=5)

    assert executed == ["changed"]
    assert result["tool_trace"][0]["approval"] == "approved"
    request = service.pending()
    assert request == []  # resolved, not dangling


def test_org_denial_keeps_tool_blocked(tmp_path):
    broker, service, approver_private = _live_setup(tmp_path)
    responder = threading.Thread(
        target=_respond_pending,
        args=(service, approver_private),
        kwargs={"decision": "denied"},
    )
    responder.start()

    result, executed = _run_tool_call(broker, progress_callback=_deny_locally(broker))
    responder.join(timeout=5)

    assert executed == []
    assert result["tool_trace"][0]["approval"] == "denied"


def test_org_service_error_uses_declared_offline_semantics(tmp_path):
    broker, service, _ = _live_setup(tmp_path, offline="auto_deny")

    def broken(**_kwargs):
        raise RuntimeError("org approval service unreachable")

    service.create_request = broken  # service outage mid-flight
    result, executed = _run_tool_call(broker, progress_callback=_deny_locally(broker))
    assert executed == []
    # auto_deny: an unreachable organization service can never grant.
    assert result["tool_trace"][0]["approval"] == "denied"

    broker, service, _ = _live_setup(tmp_path / "second", offline="local_approval")
    service.create_request = broken
    broker.timeout_seconds = 0.05  # let the local gate time out on its own
    result, executed = _run_tool_call(broker)
    assert executed == []
    # local_approval: the local broker's own outcome stands unchanged.
    assert result["tool_trace"][0]["approval"] == "timeout"


def test_no_org_policy_means_zero_behavior_change(tmp_path):
    broker, service, _ = _live_setup(tmp_path, with_policy=False)

    result, executed = _run_tool_call(broker, progress_callback=_deny_locally(broker))

    assert executed == []
    assert result["tool_trace"][0]["approval"] == "denied"
    assert service.pending() == []  # escalation never engaged


def test_out_of_scope_request_keeps_broker_decision(tmp_path):
    broker, service, _ = _live_setup(tmp_path, risk_levels=("critical",))

    result, executed = _run_tool_call(broker, progress_callback=_deny_locally(broker))

    assert executed == []
    assert result["tool_trace"][0]["approval"] == "denied"
    assert service.pending() == []


def test_project_selector_engages_only_for_matching_project(tmp_path):
    _broker, service, approver_private = _live_setup(
        tmp_path, project_keys=("proj-a",)
    )
    gate = OrgApprovalGate(
        service, poll_interval=0.005, project_key_resolver=lambda: "proj-a"
    )
    broker = ApprovalBroker(timeout_seconds=2, mode="gate", org_gate=gate)
    responder = threading.Thread(
        target=_respond_pending,
        args=(service, approver_private),
        kwargs={"project_key": "proj-a"},
    )
    responder.start()

    result, executed = _run_tool_call(broker, progress_callback=_deny_locally(broker))
    responder.join(timeout=5)

    assert executed == ["changed"]
    assert result["tool_trace"][0]["approval"] == "approved"

    # A different live project is outside the policy's declared scope.
    gate_other = OrgApprovalGate(
        service, poll_interval=0.005, project_key_resolver=lambda: "proj-b"
    )
    broker_other = ApprovalBroker(timeout_seconds=2, mode="gate", org_gate=gate_other)
    result, executed = _run_tool_call(
        broker_other, progress_callback=_deny_locally(broker_other)
    )

    assert executed == []
    assert result["tool_trace"][0]["approval"] == "denied"
    assert service.pending() == []  # escalation never engaged for proj-b


def test_unattended_auto_deny_is_never_escalated(tmp_path):
    broker, service, _ = _live_setup(tmp_path, broker_mode="auto_deny")

    result, executed = _run_tool_call(broker)

    assert executed == []
    assert result["tool_trace"][0]["approval"] == "denied"
    assert service.pending() == []  # no organization request in unattended runs


def test_live_chain_rejects_replay_and_cross_run_reuse(tmp_path):
    broker, service, approver_private = _live_setup(tmp_path)
    captured: dict[str, str] = {}

    def approve_and_capture():
        request = _respond_pending(service, approver_private)
        captured.update(request)

    responder = threading.Thread(target=approve_and_capture)
    responder.start()
    _result, executed = _run_tool_call(broker, progress_callback=_deny_locally(broker))
    responder.join(timeout=5)
    assert executed == ["changed"]

    # Replay the consumed nonce/response against the resolved request.
    replay = sign_approval_response(
        {
            "request_hash": captured["request_hash"],
            "nonce": captured["nonce"],
            "approver_id": "ops-1",
            "decision": "approved",
        },
        approver_private,
    )
    with pytest.raises(OrgApprovalError) as caught:
        service.submit_response(captured["request_id"], replay)
    assert caught.value.reason == "already_resolved"

    # Cross-run reuse of the approved request is refused at execution time.
    with pytest.raises(OrgApprovalError) as caught:
        service.authorize(
            captured["request_id"],
            run_id="run-2",
            tool_call_id="call-1",
            arguments={"value": "changed"},
        )
    assert caught.value.reason == "binding_mismatch"


def test_mobile_org_approval_list_is_value_free(tmp_path):
    payload = {
        "items": [
            {
                "request_id": "orgappr_1",
                "request_hash": "f" * 64,
                "nonce": "secret-nonce",
                "org_id": "acme",
                "run_id": "run-1",
                "tool_call_id": "call-1",
                "tool_name": "run_project_command",
                "risk_level": "high",
                "summary": "推送当前分支（脱敏预览）",
                "arguments_preview": {"program": "git", "arguments": "push origin main"},
                "arguments_sha256": "e" * 64,
                "status": "pending",
                "approver_id": None,
                "created_at": 1.0,
                "expires_at": 2.0,
            }
        ],
        "count": 1,
        "offline_behavior": "auto_deny",
    }
    calls = []

    def get(url):
        calls.append(url)
        return payload

    adapter = BigboxAdapter("http://127.0.0.1:9876", get_json=get)
    result = adapter.invoke({"type": "org_approval_list_request"})

    assert calls == ["http://127.0.0.1:9876/api/org-approvals"]
    assert result["type"] == "org_approval_list"
    assert result["count"] == 1
    item = result["items"][0]
    assert set(item) == {"request_id", "risk_level", "summary", "expires_at"}
    blob = str(result)
    assert "secret-nonce" not in blob
    assert "push origin main" not in blob
    assert "request_hash" not in blob

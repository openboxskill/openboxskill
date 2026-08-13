"""Organization approvals: signed responses, replay protection, offline semantics."""

from __future__ import annotations

import time
from base64 import b64encode
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from capabilities.org_approvals import (
    OrgApprovalError,
    OrgApprovalService,
    sign_approval_response,
)
from capabilities.org_policy import OrgPolicyStore, sign_policy_package

NOW = datetime.now(UTC)


def _keypair():
    private = Ed25519PrivateKey.generate()
    public = b64encode(
        private.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    ).decode("ascii")
    return private, public


def _service(
    tmp_path,
    *,
    offline="auto_deny",
    risk_levels=("high",),
    tools=("run_project_command",),
    approvers=None,
    with_policy=True,
):
    org_private, org_public = _keypair()
    approver_private, approver_public = _keypair()
    database = tmp_path / f"org-{uuid4().hex[:8]}.sqlite"
    store = OrgPolicyStore(database)
    store.add_key("acme", org_public)
    if with_policy:
        approver_entries = (
            approvers
            if approvers is not None
            else [{"approver_id": "ops-1", "public_key": approver_public}]
        )
        envelope = sign_policy_package(
            {
                "org_id": "acme",
                "revision": 1,
                "not_before": (NOW - timedelta(days=1)).isoformat(),
                "not_after": (NOW + timedelta(days=30)).isoformat(),
                "selectors": {"host_ids": [], "project_keys": []},
                "policy": {"max_command_mode": "controlled"},
                "approvals": {
                    "offline": offline,
                    "risk_levels": list(risk_levels),
                    "tools": list(tools),
                    "approvers": approver_entries,
                },
            },
            org_private,
        )
        assert store.import_envelope(envelope)["status"] == "applied"
    service = OrgApprovalService(database, store)
    return service, approver_private, approver_public, database


def _request(service, **overrides):
    values = {
        "run_id": "run-1",
        "tool_call_id": "call-1",
        "tool_name": "run_project_command",
        "risk_level": "high",
        "summary": "run git push (preview)",
        "arguments_preview": {"program": "git", "arguments": "[push]"},
        "arguments": {"program": "git", "arguments": ["push", "origin", "main"]},
        "ttl_seconds": 300.0,
    }
    values.update(overrides)
    return service.create_request(**values)


def _response(private, request, *, decision="approved", approver_id="ops-1"):
    return sign_approval_response(
        {
            "request_hash": request["request_hash"],
            "nonce": request["nonce"],
            "approver_id": approver_id,
            "decision": decision,
        },
        private,
    )


def test_signed_response_approves_and_authorizes_same_call(tmp_path):
    service, approver_private, _, _db = _service(tmp_path)
    request = _request(service)
    assert request["status"] == "pending"
    assert "rm -rf" not in str(request)

    result = service.submit_response(
        request["request_id"], _response(approver_private, request)
    )
    assert result["decision"] == "approved"

    authorized = service.authorize(
        request["request_id"],
        run_id="run-1",
        tool_call_id="call-1",
        arguments={"program": "git", "arguments": ["push", "origin", "main"]},
    )
    assert authorized["decision"] == "approved"


def test_replayed_response_nonce_is_rejected(tmp_path):
    service, approver_private, _, _db = _service(tmp_path)
    request = _request(service)
    envelope = _response(approver_private, request)
    service.submit_response(request["request_id"], envelope)
    with pytest.raises(OrgApprovalError) as caught:
        service.submit_response(request["request_id"], envelope)
    assert caught.value.reason == "already_resolved"


def test_response_for_other_request_is_rejected(tmp_path):
    service, approver_private, _, _db = _service(tmp_path)
    first = _request(service)
    second = _request(service, tool_call_id="call-2")
    envelope = _response(approver_private, first)
    with pytest.raises(OrgApprovalError) as caught:
        service.submit_response(second["request_id"], envelope)
    assert caught.value.reason == "binding_mismatch"


def test_expired_request_is_rejected(tmp_path):
    service, approver_private, _, _db = _service(tmp_path)
    request = _request(service, ttl_seconds=1.0, now=time.time() - 10)
    with pytest.raises(OrgApprovalError) as caught:
        service.submit_response(
            request["request_id"], _response(approver_private, request)
        )
    assert caught.value.reason == "expired"
    assert service.get(request["request_id"])["status"] == "expired"


def test_argument_substitution_breaks_authorization(tmp_path):
    service, approver_private, _, _db = _service(tmp_path)
    request = _request(service)
    service.submit_response(request["request_id"], _response(approver_private, request))
    with pytest.raises(OrgApprovalError) as caught:
        service.authorize(
            request["request_id"],
            run_id="run-1",
            tool_call_id="call-1",
            arguments={"program": "git", "arguments": ["push", "--force"]},
        )
    assert caught.value.reason == "binding_mismatch"


def test_cross_run_use_is_rejected(tmp_path):
    service, approver_private, _, _db = _service(tmp_path)
    request = _request(service)
    service.submit_response(request["request_id"], _response(approver_private, request))
    with pytest.raises(OrgApprovalError) as caught:
        service.authorize(
            request["request_id"],
            run_id="run-2",
            tool_call_id="call-1",
            arguments={"program": "git", "arguments": ["push", "origin", "main"]},
        )
    assert caught.value.reason == "binding_mismatch"


def test_approver_outside_policy_list_is_rejected(tmp_path):
    service, _, _, _db = _service(tmp_path)
    stranger_private, _stranger_public = _keypair()
    request = _request(service)
    with pytest.raises(OrgApprovalError) as caught:
        service.submit_response(
            request["request_id"],
            _response(stranger_private, request, approver_id="stranger"),
        )
    assert caught.value.reason == "unknown_approver"


def test_bad_response_signature_is_rejected(tmp_path):
    service, approver_private, _, _db = _service(tmp_path)
    other_private, _ = _keypair()
    request = _request(service)
    envelope = _response(approver_private, request)
    envelope["decision"] = "denied"  # tamper after signing
    with pytest.raises(OrgApprovalError) as caught:
        service.submit_response(request["request_id"], envelope)
    assert caught.value.reason == "bad_signature"
    with pytest.raises(OrgApprovalError) as caught:
        service.submit_response(request["request_id"], _response(other_private, request))
    assert caught.value.reason == "bad_signature"


def test_scope_rules_gate_request_creation(tmp_path):
    service, _, _, _db = _service(tmp_path, risk_levels=("critical",))
    with pytest.raises(OrgApprovalError) as caught:
        _request(service, risk_level="high")
    assert caught.value.reason == "out_of_scope"

    service, _, _, _db = _service(tmp_path, tools=("delegate_to_codex",))
    with pytest.raises(OrgApprovalError) as caught:
        _request(service)
    assert caught.value.reason == "out_of_scope"

    service, _, _, _db = _service(tmp_path, approvers=[])
    with pytest.raises(OrgApprovalError) as caught:
        _request(service)
    assert caught.value.reason == "org_approval_unavailable"

    service, _, _, _db = _service(tmp_path, with_policy=False)
    with pytest.raises(OrgApprovalError) as caught:
        _request(service)
    assert caught.value.reason == "org_approval_unavailable"


def test_offline_behavior_follows_policy_and_defaults_to_none(tmp_path):
    service, _, _, _db = _service(tmp_path, offline="auto_deny")
    assert service.offline_behavior() == "auto_deny"
    service, _, _, _db = _service(tmp_path, offline="local_approval")
    assert service.offline_behavior() == "local_approval"
    service, _, _, _db = _service(tmp_path, with_policy=False)
    assert service.offline_behavior() is None


def test_restart_recovers_pending_and_reaps_expired(tmp_path):
    service, approver_private, _, _db = _service(tmp_path)
    live = _request(service)
    stale = _request(service, tool_call_id="call-2", ttl_seconds=1.0, now=time.time() - 10)

    reopened = OrgApprovalService(_db, service.policy_store)
    pending_ids = {item["request_id"] for item in reopened.pending()}
    assert live["request_id"] in pending_ids
    assert stale["request_id"] in pending_ids  # durable until reaped

    reaped = reopened.recover()
    assert reaped == 1
    assert reopened.get(stale["request_id"])["status"] == "expired"
    with pytest.raises(OrgApprovalError) as caught:
        reopened.submit_response(
            stale["request_id"], _response(approver_private, stale)
        )
    assert caught.value.reason == "expired"

    # A live pending request can still be resolved after a restart.
    result = reopened.submit_response(
        live["request_id"], _response(approver_private, live)
    )
    assert result["decision"] == "approved"


def test_mobile_projection_is_value_free(tmp_path):
    service, _, _, _db = _service(tmp_path)
    request = _request(service)
    projection = service.mobile_projection(request)
    assert set(projection) == {"request_id", "risk_level", "summary", "expires_at"}
    assert projection["risk_level"] == "high"
    assert "git" not in str(projection.get("arguments_preview", ""))
    assert "push" not in str({key: value for key, value in projection.items() if key != "summary"})

"""Organization policy packages: signature, revision, selectors, fail-closed merge."""

from __future__ import annotations

import json
import sqlite3
from base64 import b64encode
from datetime import UTC, datetime, timedelta

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from capabilities.manager import CapabilityManager
from capabilities.org_policy import OrgPolicyStore, sign_policy_package
from capabilities.permission_rules import PermissionRuleDenied
from capabilities.task_permissions import GlobalPermissionGuard

NOW = datetime.now(UTC)


def _keypair():
    private = Ed25519PrivateKey.generate()
    public = b64encode(
        private.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    ).decode("ascii")
    return private, public


def _envelope(
    private,
    *,
    org_id="acme",
    revision=1,
    not_before=None,
    not_after=None,
    selectors=None,
    policy=None,
    approvals=None,
):
    payload = {
        "org_id": org_id,
        "revision": revision,
        "not_before": (not_before or NOW - timedelta(days=1)).isoformat(),
        "not_after": (not_after or NOW + timedelta(days=30)).isoformat(),
        "selectors": selectors or {"host_ids": [], "project_keys": []},
        "policy": policy if policy is not None else {"max_command_mode": "controlled"},
        "approvals": approvals,
    }
    return sign_policy_package(payload, private)


def _store(tmp_path) -> OrgPolicyStore:
    return OrgPolicyStore(tmp_path / "org_policy.sqlite")


def _manager(tmp_path, *, host_id="host-1"):
    return CapabilityManager(
        tmp_path / "capabilities.json",
        runtime_workspace=tmp_path,
        skill_roots=[],
        plugin_roots=[],
        org_policy_db=tmp_path / "org_policy.sqlite",
        org_host_id=host_id,
    )


def test_valid_signature_applies_and_narrows(tmp_path):
    private, public = _keypair()
    project = tmp_path / "project"
    project.mkdir()
    store = _store(tmp_path)
    store.add_key("acme", public)

    result = store.import_envelope(
        _envelope(
            private,
            policy={
                "allowed_roots": [str(project)],
                "denied_commands": [["git", "push"]],
                "max_command_mode": "controlled",
            },
        )
    )

    assert result["status"] == "applied"
    manager = _manager(tmp_path)
    effective = manager.update_permissions(
        {
            "roots": [str(tmp_path)],
            "command_mode": "full",
            "manager_access": True,
            "execution_owner": "manager",
            "denied_paths": [],
            "read_only_paths": [],
            "allowed_commands": [],
            "denied_commands": [],
        }
    )
    assert effective["roots"] == [str(project.resolve())]
    assert effective["command_mode"] == "controlled"
    assert effective["denied_commands"] == [["git", "push"]]
    org = effective["org_policy"]
    assert org["status"] == "active"
    assert org["orgs"][0]["revision"] == 1
    assert org["orgs"][0]["signature"] == "verified"


def test_unknown_signer_is_rejected_and_keeps_last_good_policy(tmp_path):
    private, _public = _keypair()
    other_private, other_public = _keypair()
    store = _store(tmp_path)
    store.add_key("acme", other_public)
    assert store.import_envelope(_envelope(other_private, revision=1))["status"] == "applied"

    rejected = store.import_envelope(_envelope(private, org_id="stranger", revision=1))
    assert rejected["status"] == "rejected"
    assert rejected["reason"] == "unknown_signer"

    layers = store.layers()
    assert len(layers) == 1
    assert layers[0]["org_id"] == "acme"
    assert layers[0]["status"] == "active"


def test_tampered_content_and_wrong_key_are_rejected(tmp_path):
    private, public = _keypair()
    wrong_private, _ = _keypair()
    store = _store(tmp_path)
    store.add_key("acme", public)

    tampered = _envelope(private, revision=1)
    tampered["policy"] = {"max_command_mode": "full"}
    assert store.import_envelope(tampered)["reason"] == "bad_signature"
    assert store.import_envelope(_envelope(wrong_private, revision=1))["reason"] == "bad_signature"
    assert store.layers() == []


def test_revision_regression_and_conflict_are_rejected(tmp_path):
    private, public = _keypair()
    store = _store(tmp_path)
    store.add_key("acme", public)
    assert store.import_envelope(_envelope(private, revision=5))["status"] == "applied"

    regressed = store.import_envelope(_envelope(private, revision=4))
    assert regressed["reason"] == "revision_regressed"

    conflict = _envelope(private, revision=5, policy={"max_command_mode": "off"})
    assert store.import_envelope(conflict)["reason"] == "revision_conflict"

    unchanged = store.import_envelope(_envelope(private, revision=5))
    assert unchanged["status"] == "unchanged"

    layers = store.layers()
    assert layers[0]["revision"] == 5
    assert layers[0]["status"] == "active"


def test_expired_and_not_yet_valid_packages_are_rejected(tmp_path):
    private, public = _keypair()
    store = _store(tmp_path)
    store.add_key("acme", public)

    expired = store.import_envelope(
        _envelope(
            private,
            not_before=NOW - timedelta(days=10),
            not_after=NOW - timedelta(days=1),
        )
    )
    assert expired["reason"] == "expired"

    future = store.import_envelope(
        _envelope(
            private,
            not_before=NOW + timedelta(days=1),
            not_after=NOW + timedelta(days=10),
        )
    )
    assert future["reason"] == "not_yet_valid"
    assert store.layers() == []


def test_revocation_rejects_imports_and_fails_closed_but_keeps_reads(tmp_path):
    private, public = _keypair()
    (tmp_path / "note.txt").write_text("readable", encoding="utf-8")
    store = _store(tmp_path)
    store.add_key("acme", public)
    assert store.import_envelope(_envelope(private, revision=1))["status"] == "applied"

    store.revoke_key("acme")
    assert store.import_envelope(_envelope(private, revision=2))["reason"] == "revoked_signer"

    manager = _manager(tmp_path)
    policy = manager.snapshot()["permissions"]
    assert policy["org_policy"]["status"] == "revoked_blocked"
    assert policy["command_mode"] == "off"
    guard = GlobalPermissionGuard(tmp_path, [tmp_path], policy)
    guard.check_tool("read_workspace_file", {"relative_path": "note.txt"})
    with pytest.raises(PermissionRuleDenied):
        guard.check_tool("delegate_to_codex", {"prompt": "x"})
    with pytest.raises(PermissionRuleDenied):
        guard.check_tool("run_project_command", {"program": "git"})
    with pytest.raises(PermissionRuleDenied):
        guard.check_tool("mcp__server__tool", {})


def test_host_and_project_selectors_gate_application(tmp_path):
    private, public = _keypair()
    project = tmp_path / "project"
    project.mkdir()
    store = _store(tmp_path)
    store.add_key("acme", public)
    store.import_envelope(
        _envelope(
            private,
            selectors={"host_ids": ["host-9"], "project_keys": []},
            policy={"allowed_roots": [str(project)]},
        )
    )
    manager = _manager(tmp_path, host_id="host-1")
    policy = manager.snapshot()["permissions"]
    assert policy["org_policy"]["status"] == "not_selected"
    assert policy["roots"] == [str(tmp_path.resolve())]

    selected = _store(tmp_path)
    layer = selected.layers(host_id="host-9")[0]
    assert layer["status"] == "active"

    store2 = OrgPolicyStore(tmp_path / "other.sqlite")
    store2.add_key("acme", public)
    store2.import_envelope(
        _envelope(
            private,
            selectors={"host_ids": [], "project_keys": ["git_abc"]},
            policy={"max_command_mode": "off"},
        )
    )
    assert store2.layers(project_key="git_nope")[0]["status"] == "not_selected"
    assert store2.layers(project_key="git_abc")[0]["status"] == "active"


def test_org_layer_only_tightens_managed_and_user_policy(tmp_path):
    private, public = _keypair()
    project = tmp_path / "project"
    child = project / "child"
    child.mkdir(parents=True)
    managed_path = tmp_path / "managed.json"
    managed_path.write_text(
        json.dumps({"allowed_roots": [str(project)], "max_command_mode": "controlled"}),
        encoding="utf-8",
    )
    store = _store(tmp_path)
    store.add_key("acme", public)
    store.import_envelope(
        _envelope(
            private,
            policy={
                "allowed_roots": [str(child)],
                "denied_commands": [["git", "push"]],
                "max_command_mode": "full",
            },
        )
    )
    manager = CapabilityManager(
        tmp_path / "capabilities.json",
        runtime_workspace=tmp_path,
        skill_roots=[],
        plugin_roots=[],
        admin_policy_path=managed_path,
        org_policy_db=tmp_path / "org_policy.sqlite",
        org_host_id="host-1",
    )
    effective = manager.update_permissions(
        {
            "roots": [str(tmp_path)],
            "command_mode": "full",
            "manager_access": True,
            "execution_owner": "manager",
            "denied_paths": [],
            "read_only_paths": [],
            "allowed_commands": [],
            "denied_commands": [["rm"]],
        }
    )
    # Intersection of user/managed/org roots; org cannot widen managed bounds.
    assert effective["roots"] == [str(child.resolve())]
    # min(user=full, managed=controlled, org=full)
    assert effective["command_mode"] == "controlled"
    # deny lists union across all three layers
    assert effective["denied_commands"] == [["rm"], ["git", "push"]]
    assert effective["admin_policy"]["status"] == "active"
    assert effective["org_policy"]["status"] == "active"


def test_corrupted_stored_policy_fails_closed_without_touching_reads(tmp_path):
    private, public = _keypair()
    (tmp_path / "note.txt").write_text("readable", encoding="utf-8")
    store = _store(tmp_path)
    store.add_key("acme", public)
    store.import_envelope(_envelope(private, revision=1))

    database = tmp_path / "org_policy.sqlite"
    with sqlite3.connect(database) as connection:
        connection.execute(
            "UPDATE org_policies SET envelope_json=? WHERE org_id='acme'",
            ('{"forged": true}',),
        )

    manager = _manager(tmp_path)
    policy = manager.snapshot()["permissions"]
    assert policy["org_policy"]["status"] == "invalid_blocked"
    assert policy["command_mode"] == "off"
    assert policy["roots"] == [str(tmp_path.resolve())]
    guard = GlobalPermissionGuard(tmp_path, [tmp_path], policy)
    guard.check_tool("read_workspace_file", {"relative_path": "note.txt"})
    with pytest.raises(PermissionRuleDenied):
        guard.check_tool("delegate_to_kimi_code", {"prompt": "x"})


def test_expired_stored_policy_blocks_high_risk_paths_at_layer_time(tmp_path):
    private, public = _keypair()
    store = _store(tmp_path)
    store.add_key("acme", public)
    store.import_envelope(
        _envelope(
            private,
            not_before=NOW - timedelta(days=2),
            not_after=NOW + timedelta(hours=1),
        )
    )
    later = NOW + timedelta(days=2)
    layers = store.layers(now=later)
    assert layers[0]["status"] == "expired_blocked"


def test_restart_restores_verified_policy_revision_and_receipts(tmp_path):
    private, public = _keypair()
    store = _store(tmp_path)
    store.add_key("acme", public)
    envelope = _envelope(private, revision=3)
    store.import_envelope(envelope)
    store.import_envelope({**envelope, "signature": "AAAA"})

    reopened = _store(tmp_path)
    layers = reopened.layers()
    assert layers[0]["revision"] == 3
    assert layers[0]["status"] == "active"

    receipts = reopened.events()
    outcomes = {(event["action"], event["outcome"]) for event in receipts}
    assert ("apply", "applied") in outcomes
    assert ("import", "rejected") in outcomes
    # Receipts are value-free: only hashes, revisions, outcomes, timestamps.
    blob = json.dumps(receipts)
    assert "max_command_mode" not in blob
    assert "AAAA" not in blob  # the forged signature value is never persisted
    for event in receipts:
        assert set(event) == {
            "event_id",
            "org_id",
            "action",
            "outcome",
            "reason",
            "revision",
            "payload_hash",
            "created_at",
        }


def test_org_policy_api_is_import_refresh_only(tmp_path):
    from fastapi.testclient import TestClient

    from config.settings import Settings
    from web.app import create_app

    private, public = _keypair()
    settings = Settings(
        _env_file=None,
        llm_provider="local",
        memory_backend="local",
        bigbox_memory_dir=tmp_path / "data",
        agent_workspace=tmp_path,
        goal_continuation_enabled=False,
        checkpoint_enabled=False,
    )
    manager = CapabilityManager(
        tmp_path / "capabilities.json",
        runtime_workspace=tmp_path,
        skill_roots=[],
        plugin_roots=[],
        managed_plugin_root=tmp_path / "plugins",
        org_policy_db=tmp_path / "org_policy.sqlite",
        org_host_id="host-1",
    )
    client = TestClient(
        create_app(
            settings,
            env_path=tmp_path / ".env",
            capability_manager=manager,
            background_workers=False,
        )
    )

    status = client.get("/api/org-policy")
    assert status.status_code == 200
    body = status.json()
    assert body["org_policy"]["status"] == "inactive"
    assert body["editable"] is False
    assert body["host_id"] == "host-1"

    trusted = client.post(
        "/api/org-policy/keys", json={"org_id": "acme", "public_key": public}
    )
    assert trusted.status_code == 200

    imported = client.post(
        "/api/org-policy/import",
        json={
            "envelope": _envelope(
                private, revision=1, policy={"max_command_mode": "controlled"}
            )
        },
    )
    assert imported.status_code == 200, imported.text
    assert imported.json()["status"] == "applied"

    body = client.get("/api/org-policy").json()
    org = body["org_policy"]["orgs"][0]
    assert body["org_policy"]["status"] == "active"
    assert org["revision"] == 1
    assert org["signature"] == "verified"
    assert org["not_after"]
    assert org["source"] == "api"
    assert org["tightening"]["max_command_mode"] == "controlled"
    assert body["receipts"]

    refreshed = client.post("/api/org-policy/refresh")
    assert refreshed.status_code == 200
    assert refreshed.json()["results"] == [{"org_id": "acme", "status": "active"}]

    forged = _envelope(private, revision=2)
    forged["policy"] = {"max_command_mode": "full"}
    rejected = client.post("/api/org-policy/import", json={"envelope": forged})
    assert rejected.status_code == 403
    assert rejected.json()["detail"]["reason"] == "bad_signature"

    # The organization layer has no editing endpoints at all.
    assert client.put("/api/org-policy", json={}).status_code == 405
    assert client.delete("/api/org-policy").status_code == 405

    revoked = client.delete("/api/org-policy/keys/acme")
    assert revoked.status_code == 200
    body = client.get("/api/org-policy").json()
    assert body["org_policy"]["status"] == "revoked_blocked"


def test_local_file_transport_is_confined_to_authorized_roots(tmp_path):
    from capabilities.org_policy import LocalFileTransport, OrgPolicyError

    private, public = _keypair()
    inside = tmp_path / "bundle.json"
    inside.write_text(
        json.dumps(_envelope(private, revision=1)), encoding="utf-8"
    )
    transport = LocalFileTransport(inside, allowed_root=tmp_path)
    envelope = transport.fetch_envelope()
    assert envelope["org_id"] == "acme"

    store = _store(tmp_path)
    store.add_key("acme", public)
    result = store.import_envelope(envelope, source="local_file")
    assert result["status"] == "applied"
    assert store.layers()[0]["source"] == "local_file"

    outside = tmp_path.parent / "outside-org-bundle.json"
    outside.write_text(json.dumps(_envelope(private, revision=2)), encoding="utf-8")
    try:
        with pytest.raises(OrgPolicyError):
            LocalFileTransport(outside, allowed_root=tmp_path).fetch_envelope()
    finally:
        outside.unlink()

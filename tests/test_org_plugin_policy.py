"""Organization plugin/Hook policy: payload validation, tightening merge, fail closed."""

from __future__ import annotations

import asyncio
import json
import sys
from base64 import b64encode
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from capabilities.hooks import HookManager
from capabilities.org_plugin_policy import (
    merge_plugin_policies,
    normalize_plugin_policy,
    org_policy_mobile_projection,
    resolve_org_plugin_policy,
)
from capabilities.org_policy import OrgPolicyStore, sign_policy_package
from capabilities.plugins import PluginError, PluginManager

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
    plugin_policy=None,
    not_after=None,
):
    payload = {
        "org_id": org_id,
        "revision": revision,
        "not_before": (NOW - timedelta(days=1)).isoformat(),
        "not_after": (not_after or NOW + timedelta(days=30)).isoformat(),
        "selectors": {"host_ids": [], "project_keys": []},
        "policy": {},
        "approvals": None,
    }
    if plugin_policy is not None:
        payload["plugin_policy"] = plugin_policy
    return sign_policy_package(payload, private)


def _store(tmp_path: Path, private=None, public=None, org_id="acme") -> OrgPolicyStore:
    store = OrgPolicyStore(tmp_path / "org_policy.sqlite")
    if public is not None:
        store.add_key(org_id, public)
    return store


def _plugin(
    root: Path,
    *,
    name="Hook Plugin",
    command: str | None = None,
    timeout: float = 5,
) -> Path:
    plugin = root / "plugin"
    manifest = plugin / ".codex-plugin"
    hooks = plugin / "hooks"
    manifest.mkdir(parents=True)
    hooks.mkdir()
    script = plugin / "hook.py"
    script.write_text(
        "import json,sys,time\n"
        "data=json.load(sys.stdin)\n"
        "if data.get('sleep'): time.sleep(float(data['sleep']))\n"
        "print(json.dumps({'systemMessage':'ok'}))\n",
        encoding="utf-8",
    )
    (manifest / "plugin.json").write_text(
        json.dumps({"name": name, "version": "1.0.0"}),
        encoding="utf-8",
    )
    (hooks / "hooks.json").write_text(
        json.dumps(
            {
                "hooks": {
                    "UserPromptSubmit": [
                        {
                            "hooks": [
                                {
                                    "type": "command",
                                    "command": command
                                    or f'"{sys.executable}" "{script}"',
                                    "timeout": timeout,
                                }
                            ]
                        }
                    ]
                }
            }
        ),
        encoding="utf-8",
    )
    return plugin


def _managers(tmp_path: Path, plugin: Path) -> tuple[PluginManager, HookManager, OrgPolicyStore]:
    store = OrgPolicyStore(tmp_path / "org_policy.sqlite")
    plugins = PluginManager(
        tmp_path / "plugins.sqlite",
        discovery_roots=[plugin.parent],
        managed_root=tmp_path / "managed",
        allowed_source_roots=[tmp_path],
    )
    plugins.set_org_policy_provider(lambda: resolve_org_plugin_policy(store))
    hooks = HookManager(
        tmp_path / "hooks.sqlite",
        plugin_manager=plugins,
        data_root=tmp_path / "data",
    )
    hooks.set_org_policy_provider(lambda: resolve_org_plugin_policy(store))
    return plugins, hooks, store


# ---- payload validation -----------------------------------------------------


def test_plugin_policy_payload_parses_inside_signed_envelope(tmp_path):
    private, public = _keypair()
    store = _store(tmp_path, private, public)
    result = store.import_envelope(
        _envelope(
            private,
            plugin_policy={
                "denied_plugins": ["Hook Plugin"],
                "disable_hook_debugger": True,
                "hook_timeout_max_seconds": 30,
            },
        )
    )
    assert result["status"] == "applied"
    layer = store.layers()[0]
    assert layer["plugin_policy"]["denied_plugins"] == ["hook plugin"]
    assert layer["plugin_policy"]["disable_hook_debugger"] is True
    assert layer["plugin_policy"]["hook_timeout_max_seconds"] == 30.0


def test_tampered_plugin_policy_fails_signature_verification(tmp_path):
    private, public = _keypair()
    store = _store(tmp_path, private, public)
    envelope = _envelope(private, plugin_policy={"denied_plugins": ["Hook Plugin"]})
    envelope["plugin_policy"] = {"denied_plugins": []}
    result = store.import_envelope(envelope)
    assert result["status"] == "rejected"
    assert result["reason"] == "bad_signature"


def test_invalid_plugin_policy_payload_is_rejected(tmp_path):
    private, public = _keypair()
    store = _store(tmp_path, private, public)
    result = store.import_envelope(
        _envelope(private, plugin_policy={"allowed_component_types": ["shell"]})
    )
    assert result["status"] == "rejected"
    assert result["reason"] == "invalid"


def test_revision_regress_and_expiry_still_rejected_with_plugin_payload(tmp_path):
    private, public = _keypair()
    store = _store(tmp_path, private, public)
    assert store.import_envelope(
        _envelope(private, revision=2, plugin_policy={"denied_plugins": ["a"]})
    )["status"] == "applied"
    regressed = store.import_envelope(
        _envelope(private, revision=1, plugin_policy={"denied_plugins": ["b"]})
    )
    assert regressed["reason"] == "revision_regressed"
    expired = store.import_envelope(
        _envelope(
            private,
            revision=3,
            plugin_policy={"denied_plugins": ["c"]},
            not_after=NOW - timedelta(hours=1),
        )
    )
    assert expired["reason"] == "expired"


def test_caps_only_tighten_looser_values_clamp_to_defaults():
    policy = normalize_plugin_policy(
        {"hook_timeout_max_seconds": 900, "hook_background_concurrency_max": 64}
    )
    assert policy["hook_timeout_max_seconds"] == 600.0
    assert policy["hook_background_concurrency_max"] == 8
    merged = merge_plugin_policies(
        [
            normalize_plugin_policy({"hook_timeout_max_seconds": 30}),
            normalize_plugin_policy({"hook_timeout_max_seconds": 45}),
        ]
    )
    assert merged["hook_timeout_max_seconds"] == 30.0
    with pytest.raises(ValueError, match="positive"):
        normalize_plugin_policy({"hook_timeout_max_seconds": 0})
    with pytest.raises(ValueError, match="at least one"):
        normalize_plugin_policy({"hook_background_concurrency_max": 0})


def test_multiple_orgs_only_tighten(tmp_path):
    private_a, public_a = _keypair()
    private_b, public_b = _keypair()
    store = _store(tmp_path, private_a, public_a, org_id="acme")
    store.add_key("globex", public_b)
    store.import_envelope(
        _envelope(
            private_a,
            plugin_policy={
                "allowed_plugins": ["one", "two"],
                "denied_plugins": ["bad"],
            },
        )
    )
    store.import_envelope(
        _envelope(
            private_b,
            org_id="globex",
            plugin_policy={
                "allowed_plugins": ["two", "three"],
                "disable_command_hooks": True,
            },
        )
    )
    policy = resolve_org_plugin_policy(store)
    assert policy["allowed_plugins"] == {"two"}
    assert policy["denied_plugins"] == {"bad"}
    assert policy["disable_command_hooks"] is True


# ---- tightening over user trust ----------------------------------------------


def test_org_denied_plugin_cannot_be_trusted_or_enabled_by_user(tmp_path):
    plugin = _plugin(tmp_path)
    plugins, _hooks, store = _managers(tmp_path, plugin)
    private, public = _keypair()
    store.add_key("acme", public)
    store.import_envelope(
        _envelope(private, plugin_policy={"denied_plugins": ["Hook Plugin"]})
    )
    discovered = plugins.discover()[0]
    assert discovered["org_status"] == "denied"
    assert discovered["org_reason"] == "org_plugin_denied"
    with pytest.raises(PluginError, match="org_plugin_denied"):
        plugins.set_trusted(discovered["id"], True)


def test_org_deny_disables_already_trusted_plugin_execution(tmp_path):
    plugin = _plugin(tmp_path)
    plugins, hooks, store = _managers(tmp_path, plugin)
    discovered = plugins.discover()[0]
    plugins.set_trusted(discovered["id"], True)
    plugins.set_enabled(discovered["id"], True)
    hook = hooks.discover()[0]
    hooks.set_state(hook["id"], trusted=True)
    assert asyncio.run(
        hooks.run("UserPromptSubmit", {"session_id": "s"}, cwd=tmp_path)
    )

    private, public = _keypair()
    store.add_key("acme", public)
    store.import_envelope(
        _envelope(private, plugin_policy={"denied_plugins": ["Hook Plugin"]})
    )
    assert plugins.get(discovered["id"])["effective_enabled"] is False
    assert (
        asyncio.run(
            hooks.run("UserPromptSubmit", {"session_id": "s2"}, cwd=tmp_path)
        )
        == []
    )


def test_allowed_plugins_whitelist_blocks_unlisted_plugins(tmp_path):
    plugin = _plugin(tmp_path)
    plugins, _hooks, store = _managers(tmp_path, plugin)
    private, public = _keypair()
    store.add_key("acme", public)
    store.import_envelope(
        _envelope(private, plugin_policy={"allowed_plugins": ["something else"]})
    )
    discovered = plugins.discover()[0]
    assert discovered["org_status"] == "denied"
    assert discovered["org_reason"] == "org_plugin_not_allowed"


def test_required_plugin_gets_no_automatic_trust_or_enable(tmp_path):
    plugin = _plugin(tmp_path)
    plugins, _hooks, store = _managers(tmp_path, plugin)
    private, public = _keypair()
    store.add_key("acme", public)
    store.import_envelope(
        _envelope(private, plugin_policy={"required_plugins": ["Hook Plugin"]})
    )
    discovered = plugins.discover()[0]
    assert discovered["trust_status"] == "discovered"
    assert discovered["effective_enabled"] is False
    with pytest.raises(PluginError, match="trusted"):
        plugins.set_enabled(discovered["id"], True)


def test_org_pin_lock_fails_closed_on_source_drift(tmp_path):
    plugin = _plugin(tmp_path)
    plugins, _hooks, store = _managers(tmp_path, plugin)
    private, public = _keypair()
    store.add_key("acme", public)
    store.import_envelope(
        _envelope(
            private,
            plugin_policy={
                "pinned_plugins": [
                    {"plugin": "Hook Plugin", "revision": "a" * 40}
                ]
            },
        )
    )
    discovered = plugins.discover()[0]
    # No source receipt with the pinned revision: lock cannot be satisfied.
    assert discovered["org_status"] == "denied"
    assert discovered["org_reason"] == "org_pin_mismatch"
    with pytest.raises(PluginError, match="org_pin_mismatch"):
        plugins.set_trusted(discovered["id"], True)


def test_source_whitelist_and_pin_match_against_install_receipt(tmp_path):
    import sqlite3

    plugin = _plugin(tmp_path)
    plugins, _hooks, store = _managers(tmp_path, plugin)
    private, public = _keypair()
    store.add_key("acme", public)
    store.import_envelope(
        _envelope(
            private,
            plugin_policy={
                "allowed_sources": ["git"],
                "pinned_plugins": [
                    {
                        "plugin": "Hook Plugin",
                        "revision": "a" * 40,
                        "integrity": "sha512-locked",
                    }
                ],
            },
        )
    )
    discovered = plugins.discover()[0]
    connection = sqlite3.connect(plugins.database, timeout=30)
    try:
        connection.execute(
            "INSERT OR REPLACE INTO plugin_sources VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                discovered["id"],
                "internal",
                "git",
                "https://example.invalid/repo.git",
                "a" * 40,
                "sha512-locked",
                "2026-08-01T00:00:00Z",
            ),
        )
        connection.commit()
    finally:
        connection.close()
    assert plugins.get(discovered["id"])["org_status"] == "allowed"

    # Source drift: the resolved revision no longer matches the org lock.
    connection = sqlite3.connect(plugins.database, timeout=30)
    try:
        connection.execute(
            "UPDATE plugin_sources SET resolved_revision=? WHERE plugin_id=?",
            ("b" * 40, discovered["id"]),
        )
        connection.commit()
    finally:
        connection.close()
    drifted = plugins.get(discovered["id"])
    assert drifted["org_status"] == "denied"
    assert drifted["org_reason"] == "org_pin_mismatch"
    assert drifted["effective_enabled"] is False

    # A source outside the org whitelist is denied even when the pin matches.
    connection = sqlite3.connect(plugins.database, timeout=30)
    try:
        connection.execute(
            "UPDATE plugin_sources SET resolved_revision=?, source_type=? "
            "WHERE plugin_id=?",
            ("a" * 40, "npm", discovered["id"]),
        )
        connection.commit()
    finally:
        connection.close()
    outsider = plugins.get(discovered["id"])
    assert outsider["org_reason"] == "org_source_not_allowed"


def test_publisher_allowlist_requires_verified_signature(tmp_path):
    plugin = _plugin(tmp_path)
    plugins, _hooks, store = _managers(tmp_path, plugin)
    private, public = _keypair()
    store.add_key("acme", public)
    store.import_envelope(
        _envelope(private, plugin_policy={"allowed_publisher_key_ids": ["0" * 24]})
    )
    discovered = plugins.discover()[0]
    assert discovered["org_reason"] == "org_publisher_not_allowed"


def test_expired_policy_keeps_enforcing_but_blocks_new_trust(tmp_path):
    plugin = _plugin(tmp_path)
    plugins, _hooks, store = _managers(tmp_path, plugin)
    private, public = _keypair()
    store.add_key("acme", public)
    envelope = _envelope(
        private,
        plugin_policy={"denied_plugins": ["other"]},
        not_after=NOW + timedelta(hours=1),
    )
    store.import_envelope(envelope)
    later = NOW + timedelta(hours=2)
    # Simulate the wall clock moving past the validity window.
    plugins.set_org_policy_provider(
        lambda: resolve_org_plugin_policy(store, now=later)
    )
    policy = resolve_org_plugin_policy(store, now=later)
    assert policy["enforced"] is True
    assert policy["expired_only"] is True
    assert policy["new_trust_blocked"] is True
    with pytest.raises(PluginError, match="blocked"):
        plugins.set_trusted(plugins.discover()[0]["id"], True)


def test_revoked_signer_keeps_last_verified_payload_and_blocks_new_trust(tmp_path):
    plugin = _plugin(tmp_path)
    plugins, _hooks, store = _managers(tmp_path, plugin)
    private, public = _keypair()
    store.add_key("acme", public)
    store.import_envelope(
        _envelope(private, plugin_policy={"denied_plugins": ["Hook Plugin"]})
    )
    store.revoke_key("acme")
    policy = resolve_org_plugin_policy(store)
    assert policy["new_trust_blocked"] is True
    discovered = plugins.discover()[0]
    assert discovered["org_reason"] == "org_plugin_denied"
    with pytest.raises(PluginError):
        plugins.set_trusted(discovered["id"], True)


# ---- hook kill-switches -------------------------------------------------------


def test_disable_command_hooks_stops_plugin_hooks(tmp_path):
    plugin = _plugin(tmp_path)
    plugins, hooks, store = _managers(tmp_path, plugin)
    discovered = plugins.discover()[0]
    plugins.set_trusted(discovered["id"], True)
    plugins.set_enabled(discovered["id"], True)
    hook = hooks.discover()[0]
    hooks.set_state(hook["id"], trusted=True)

    private, public = _keypair()
    store.add_key("acme", public)
    store.import_envelope(
        _envelope(
            private,
            plugin_policy={"allowed_component_types": ["skills", "apps", "mcp"]},
        )
    )
    hooks.invalidate()
    gated = hooks.get(hook["id"])
    assert gated["effective_enabled"] is False
    assert gated["org_status"] == "org_component_denied"
    assert (
        asyncio.run(
            hooks.run("UserPromptSubmit", {"session_id": "s"}, cwd=tmp_path)
        )
        == []
    )


def test_disable_command_hooks_stops_user_layer_hooks(tmp_path):
    user_root = tmp_path / "user-config"
    user_root.mkdir()
    (user_root / "hooks.json").write_text(
        json.dumps(
            {
                "hooks": {
                    "UserPromptSubmit": [
                        {
                            "hooks": [
                                {
                                    "type": "command",
                                    "command": f'"{sys.executable}" -c "print(1)"',
                                }
                            ]
                        }
                    ]
                }
            }
        ),
        encoding="utf-8",
    )
    store = OrgPolicyStore(tmp_path / "org_policy.sqlite")
    plugins = PluginManager(
        tmp_path / "plugins.sqlite",
        discovery_roots=[],
        managed_root=tmp_path / "managed",
        allowed_source_roots=[tmp_path],
    )
    hooks = HookManager(
        tmp_path / "hooks.sqlite",
        plugin_manager=plugins,
        data_root=tmp_path / "data",
        user_config_root=user_root,
    )
    hooks.set_org_policy_provider(lambda: resolve_org_plugin_policy(store))
    hook = hooks.discover()[0]
    hooks.set_state(hook["id"], trusted=True)
    assert hooks.get(hook["id"])["effective_enabled"] is True

    private, public = _keypair()
    store.add_key("acme", public)
    store.import_envelope(
        _envelope(private, plugin_policy={"disable_command_hooks": True})
    )
    hooks.invalidate()
    gated = hooks.get(hook["id"])
    assert gated["effective_enabled"] is False
    assert gated["org_status"] == "org_command_hooks_disabled"
    with pytest.raises(PluginError, match="disables"):
        hooks.set_state(hook["id"], enabled=True)
    assert (
        asyncio.run(
            hooks.run("UserPromptSubmit", {"session_id": "s"}, cwd=tmp_path)
        )
        == []
    )


def test_org_disabled_debugger_rejects_preview_and_execute(tmp_path):
    plugin = _plugin(tmp_path)
    plugins, hooks, store = _managers(tmp_path, plugin)
    discovered = plugins.discover()[0]
    plugins.set_trusted(discovered["id"], True)
    plugins.set_enabled(discovered["id"], True)
    hook = hooks.discover()[0]
    hooks.set_state(hook["id"], trusted=True)

    preview = hooks.debug_preview(hook["id"], project_root=tmp_path)

    private, public = _keypair()
    store.add_key("acme", public)
    store.import_envelope(
        _envelope(private, plugin_policy={"disable_hook_debugger": True})
    )
    hooks.invalidate()
    with pytest.raises(PluginError, match="debugger is disabled"):
        hooks.debug_preview(hook["id"], project_root=tmp_path)
    # A preview issued before the policy change is also refused (fail closed).
    with pytest.raises(PluginError, match="debugger is disabled"):
        asyncio.run(
            hooks.debug_execute(preview["preview_token"], project_root=tmp_path)
        )


def test_org_timeout_cap_tightens_execution(tmp_path):
    plugin = _plugin(tmp_path, timeout=5)
    plugins, hooks, store = _managers(tmp_path, plugin)
    discovered = plugins.discover()[0]
    plugins.set_trusted(discovered["id"], True)
    plugins.set_enabled(discovered["id"], True)
    hook = hooks.discover()[0]
    hooks.set_state(hook["id"], trusted=True)

    private, public = _keypair()
    store.add_key("acme", public)
    store.import_envelope(
        _envelope(private, plugin_policy={"hook_timeout_max_seconds": 0.2})
    )
    hooks.invalidate()
    runs = asyncio.run(
        hooks.run(
            "UserPromptSubmit",
            {"session_id": "s", "sleep": 5},
            cwd=tmp_path,
        )
    )
    assert runs[0].status == "timeout"
    assert runs[0].duration_ms < 4_000


def test_org_concurrency_cap_tightens_background_slots(tmp_path):
    plugin = _plugin(tmp_path)
    _plugins, hooks, store = _managers(tmp_path, plugin)
    private, public = _keypair()
    store.add_key("acme", public)
    store.import_envelope(
        _envelope(private, plugin_policy={"hook_background_concurrency_max": 1})
    )

    async def schedule():
        hook = {
            "id": "h",
            "plugin_id": "p",
            "plugin_root": str(tmp_path),
            "source_kind": "plugin",
            "event": "PostToolUse",
        }
        hooks._schedule_background("session", hook, {"session_id": "s"}, tmp_path)
        semaphore = hooks._background_slots["session"]
        await hooks.end_session("session")
        return semaphore

    semaphore = asyncio.run(schedule())
    assert semaphore._value == 1


def test_capability_manager_exposes_read_only_org_view(tmp_path):
    from capabilities.manager import CapabilityManager

    plugin = _plugin(tmp_path)
    manager = CapabilityManager(
        tmp_path / "capabilities.json",
        runtime_workspace=tmp_path,
        skill_roots=[],
        plugin_roots=[plugin.parent],
        managed_plugin_root=tmp_path / "managed",
        org_policy_db=tmp_path / "org_policy.sqlite",
        org_host_id="host-1",
    )
    private, public = _keypair()
    manager.org_policy_store.add_key("acme", public)
    manager.org_policy_store.import_envelope(
        _envelope(
            private,
            plugin_policy={
                "denied_plugins": ["Hook Plugin"],
                "disable_hook_debugger": True,
                "required_plugins": ["missing-plugin"],
            },
        )
    )
    view = manager.org_capability_view()
    assert view["editable"] is False
    assert view["status"] == "active"
    assert view["orgs"][0]["signature"] == "verified"
    assert view["orgs"][0]["locks"]["disable_hook_debugger"] is True
    assert view["effective_capabilities"]["hook_debugger"] is False
    assert view["required_missing"] == ["missing-plugin"]
    assert view["plugin_locks"][0]["org_reason"] == "org_plugin_denied"
    assert set(view["audit"]) >= {"pending", "synced", "failed"}
    snapshot = manager.snapshot()
    assert snapshot["org_capabilities"]["disable_hook_debugger"] is True
    assert set(snapshot["org_capabilities"]["audit"]) == {
        "pending",
        "synced",
        "failed",
        "dropped_pending",
        "last_sync_at",
        "transport_configured",
    }


def test_org_plugin_policy_endpoints_are_read_only(tmp_path):
    from fastapi.testclient import TestClient

    from capabilities.manager import CapabilityManager
    from config.settings import Settings
    from web.app import create_app

    manager = CapabilityManager(
        tmp_path / "capabilities.json",
        runtime_workspace=tmp_path,
        skill_roots=[],
        plugin_roots=[],
        managed_plugin_root=tmp_path / "managed",
        org_policy_db=tmp_path / "org_policy.sqlite",
        org_host_id="host-1",
    )
    client = TestClient(
        create_app(
            Settings(_env_file=None, checkpoint_enabled=False),
            capability_manager=manager,
        )
    )
    view = client.get("/api/org-policy/plugins")
    assert view.status_code == 200
    body = view.json()
    assert body["editable"] is False
    assert body["status"] == "none"
    assert set(body["audit"]) >= {"pending", "synced", "failed"}
    sync = client.post("/api/org-policy/audit/sync")
    assert sync.status_code == 200
    assert {"enqueued", "delivered", "pending"} <= set(sync.json())


def test_mobile_projection_is_whitelisted(tmp_path):
    private, public = _keypair()
    store = _store(tmp_path, private, public)
    store.import_envelope(
        _envelope(private, plugin_policy={"denied_plugins": ["Hook Plugin"]})
    )
    projection = org_policy_mobile_projection(resolve_org_plugin_policy(store))
    assert set(projection) == {
        "status",
        "enforced",
        "new_trust_blocked",
        "disable_command_hooks",
        "disable_hook_debugger",
        "audit_expired",
        "orgs",
    }
    assert set(projection["orgs"][0]) == {
        "org_id",
        "status",
        "revision",
        "has_plugin_policy",
    }

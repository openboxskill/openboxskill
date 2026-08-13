import json
from base64 import b64encode
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from capabilities.manager import CapabilityManager
from capabilities.plugins import PluginError, PluginManager


def _plugin(root: Path, *, name: str = "demo", version: str = "1.0.0") -> Path:
    plugin = root / name
    manifest = plugin / ".codex-plugin"
    skill = plugin / "skills" / "demo-skill"
    manifest.mkdir(parents=True)
    skill.mkdir(parents=True)
    (manifest / "plugin.json").write_text(
        json.dumps(
            {
                "name": name,
                "version": version,
                "description": "Demo plugin",
                "skills": "./skills/",
                "interface": {"capabilities": ["Read", "Write"]},
            }
        ),
        encoding="utf-8",
    )
    (skill / "SKILL.md").write_text(
        "---\nname: Plugin Demo Skill\ndescription: From plugin\n---\n",
        encoding="utf-8",
    )
    return plugin


def _add_components(plugin: Path) -> None:
    manifest_path = plugin / ".codex-plugin" / "plugin.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest.update({"mcpServers": "./.mcp.json", "apps": "./.app.json"})
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    (plugin / ".mcp.json").write_text(
        json.dumps(
            {
                "mcpServers": {
                    "demo": {
                        "type": "http",
                        "url": "https://example.test/mcp",
                        "env": {"DEMO_TOKEN": "${BIGBOX_PLUGIN_TEST_TOKEN}"},
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    (plugin / ".app.json").write_text(
        json.dumps(
            {"apps": {"demo": {"id": "connector_demo", "required": True}}}
        ),
        encoding="utf-8",
    )


def _sign_plugin(manager: PluginManager, plugin: Path, private_key) -> str:
    public = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    publisher = manager.add_publisher("Test publisher", b64encode(public).decode())
    envelope = {
        "schema_version": 1,
        "algorithm": "ed25519",
        "key_id": publisher["key_id"],
        "fingerprint": manager._fingerprint(plugin),
        "source": {
            "type": "git",
            "url": "https://example.test/plugins.git",
            "sha": "a" * 40,
        },
    }
    message = json.dumps(
        envelope, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode()
    envelope["signature"] = b64encode(private_key.sign(message)).decode()
    (plugin / ".plugin-signature.json").write_text(
        json.dumps(envelope), encoding="utf-8"
    )
    return publisher["key_id"]


def test_plugin_requires_current_fingerprint_trust_before_enable(tmp_path):
    discovery = tmp_path / "discovery"
    plugin_path = _plugin(discovery)
    manager = PluginManager(
        tmp_path / "plugins.sqlite",
        discovery_roots=[discovery],
        managed_root=tmp_path / "managed",
        allowed_source_roots=[tmp_path],
    )
    plugin = manager.discover()[0]

    assert plugin["trust_status"] == "discovered"
    assert plugin["effective_enabled"] is False
    with pytest.raises(PluginError, match="trusted"):
        manager.set_enabled(plugin["id"], True)

    trusted = manager.set_trusted(plugin["id"], True)
    enabled = manager.set_enabled(plugin["id"], True)
    assert trusted["trust_status"] == "trusted"
    assert enabled["effective_enabled"] is True

    (plugin_path / "skills" / "demo-skill" / "SKILL.md").write_text(
        "---\nname: Changed\ndescription: changed\n---\n",
        encoding="utf-8",
    )
    modified = manager.get(plugin["id"])
    assert modified["trust_status"] == "modified"
    assert modified["enabled"] is True
    assert modified["effective_enabled"] is False
    assert [event["action"] for event in manager.events(plugin["id"])] == [
        "trust",
        "enable",
    ]


def test_only_trusted_enabled_plugin_contributes_skills(tmp_path):
    discovery = tmp_path / "discovery"
    _plugin(discovery)
    manager = CapabilityManager(
        tmp_path / "config" / "capabilities.json",
        skill_roots=[],
        plugin_roots=[discovery],
        managed_plugin_root=tmp_path / "managed",
        runtime_workspace=tmp_path,
    )
    plugin = manager.snapshot()["plugins"][0]
    assert all(skill["name"] != "Plugin Demo Skill" for skill in manager.snapshot()["skills"])

    manager.set_plugin_trusted(plugin["id"], True)
    manager.set_plugin_enabled(plugin["id"], True)
    snapshot = manager.snapshot()

    assert [skill["name"] for skill in snapshot["skills"] if skill["source"] == "skills"] == [
        "Plugin Demo Skill"
    ]
    assert snapshot["summary"]["plugins_enabled"] == 1


def test_install_is_bounded_untrusted_and_removal_only_moves_managed_plugin(tmp_path):
    source_root = tmp_path / "sources"
    source = _plugin(source_root, name="local-plugin")
    manager = PluginManager(
        tmp_path / "plugins.sqlite",
        discovery_roots=[source_root],
        managed_root=tmp_path / "managed",
        allowed_source_roots=[source_root],
    )

    installed = manager.install(source)
    assert installed["managed"] is True
    assert installed["trust_status"] == "discovered"
    assert installed["effective_enabled"] is False
    installed_path = Path(installed["path"])
    removed = manager.remove(installed["id"])

    assert removed["removed_at"]
    assert not installed_path.exists()
    assert any((tmp_path / "managed" / ".trash").iterdir())
    unmanaged = next(item for item in manager.discover() if not item["managed"])
    with pytest.raises(PluginError, match="Bigbox-managed"):
        manager.remove(unmanaged["id"])


def test_install_rejects_source_outside_authorized_roots(tmp_path):
    source = _plugin(tmp_path / "outside")
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    manager = PluginManager(
        tmp_path / "plugins.sqlite",
        discovery_roots=[],
        managed_root=tmp_path / "managed",
        allowed_source_roots=[allowed],
    )

    with pytest.raises(PermissionError, match="authorized roots"):
        manager.install(source)


def test_failed_install_removes_only_its_partial_temporary_copy(tmp_path, monkeypatch):
    source_root = tmp_path / "sources"
    source = _plugin(source_root)
    managed = tmp_path / "managed"
    manager = PluginManager(
        tmp_path / "plugins.sqlite",
        discovery_roots=[],
        managed_root=managed,
        allowed_source_roots=[source_root],
    )

    def fail_after_partial_copy(_source, target, **_kwargs):
        target = Path(target)
        target.mkdir(parents=True)
        (target / "partial.txt").write_text("partial", encoding="utf-8")
        raise OSError("copy interrupted")

    monkeypatch.setattr("capabilities.plugins.shutil.copytree", fail_after_partial_copy)
    with pytest.raises(OSError, match="interrupted"):
        manager.install(source)

    assert not any(path.name.startswith(".install-") for path in managed.iterdir())


def test_official_app_and_mcp_components_load_only_after_trust(tmp_path, monkeypatch):
    discovery = tmp_path / "discovery"
    plugin_path = _plugin(discovery)
    _add_components(plugin_path)
    monkeypatch.setenv("BIGBOX_PLUGIN_TEST_TOKEN", "runtime-secret")
    manager = CapabilityManager(
        tmp_path / "config" / "capabilities.json",
        skill_roots=[],
        plugin_roots=[discovery],
        managed_plugin_root=tmp_path / "managed",
        runtime_workspace=tmp_path,
    )

    plugin = manager.snapshot()["plugins"][0]
    assert manager.snapshot()["apps"] == []
    assert manager.configured_mcp_servers() == []

    manager.set_plugin_trusted(plugin["id"], True)
    manager.set_plugin_enabled(plugin["id"], True)
    snapshot = manager.snapshot()
    bundled = next(item for item in snapshot["mcp_servers"] if item["immutable"])
    private = next(item for item in manager.configured_mcp_servers() if item["immutable"])

    assert snapshot["apps"] == [
        {
            "name": "demo",
            "id": "connector_demo",
            "required": True,
            "plugin_id": plugin["id"],
            "plugin_name": "demo",
            "mcp_server_id": bundled["id"],
            "runtime_status": "ready",
        }
    ]
    assert bundled["source_plugin_id"] == plugin["id"]
    assert "environment" not in bundled
    assert private["environment"] == {"DEMO_TOKEN": "runtime-secret"}


def test_publisher_signature_tamper_and_key_revocation_fail_closed(tmp_path):
    discovery = tmp_path / "discovery"
    plugin_path = _plugin(discovery)
    manager = PluginManager(
        tmp_path / "plugins.sqlite",
        discovery_roots=[discovery],
        managed_root=tmp_path / "managed",
        allowed_source_roots=[tmp_path],
    )
    key_id = _sign_plugin(manager, plugin_path, Ed25519PrivateKey.generate())
    plugin = manager.discover()[0]
    assert plugin["signature_status"] == "verified"
    assert plugin["signed_source"]["sha"] == "a" * 40

    manager.set_trusted(plugin["id"], True, method="publisher")
    assert manager.set_enabled(plugin["id"], True)["effective_enabled"] is True
    manager.revoke_publisher(key_id)
    revoked = manager.get(plugin["id"])
    assert revoked["signature_status"] == "revoked"
    assert revoked["effective_enabled"] is False

    manager.add_publisher(
        "Restored",
        b64encode(
            # A different key cannot validate the existing signature.
            Ed25519PrivateKey.generate().public_key().public_bytes(
                encoding=serialization.Encoding.Raw,
                format=serialization.PublicFormat.Raw,
            )
        ).decode(),
    )
    (plugin_path / "skills" / "demo-skill" / "SKILL.md").write_text(
        "---\nname: Tampered\ndescription: changed\n---\n", encoding="utf-8"
    )
    assert manager.get(plugin["id"])["signature_status"] == "invalid"


def test_plugin_component_paths_and_literal_secrets_are_rejected(tmp_path):
    source_root = tmp_path / "sources"
    plugin_path = _plugin(source_root)
    manifest_path = plugin_path / ".codex-plugin" / "plugin.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["apps"] = "../outside.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    manager = PluginManager(
        tmp_path / "plugins.sqlite",
        discovery_roots=[],
        managed_root=tmp_path / "managed",
        allowed_source_roots=[source_root],
    )
    with pytest.raises(PluginError, match="start with ./"):
        manager.install(plugin_path)

    manifest["apps"] = "./.app.json"
    manifest["mcpServers"] = "./.mcp.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    (plugin_path / ".app.json").write_text(
        json.dumps({"apps": {"demo": {"id": "connector_demo"}}}), encoding="utf-8"
    )
    (plugin_path / ".mcp.json").write_text(
        json.dumps({"bad": {"command": "demo", "env": {"TOKEN": "literal-secret"}}}),
        encoding="utf-8",
    )
    with pytest.raises(PluginError, match="ENV_VAR"):
        manager.install(plugin_path)


def test_component_tamper_remains_visible_but_is_disabled(tmp_path):
    discovery = tmp_path / "discovery"
    plugin_path = _plugin(discovery)
    _add_components(plugin_path)
    manager = PluginManager(
        tmp_path / "plugins.sqlite",
        discovery_roots=[discovery],
        managed_root=tmp_path / "managed",
        allowed_source_roots=[tmp_path],
    )
    plugin = manager.discover()[0]
    manager.set_trusted(plugin["id"], True)
    manager.set_enabled(plugin["id"], True)

    (plugin_path / ".mcp.json").write_text(
        json.dumps({"bad": {"command": "demo", "env": {"TOKEN": "literal"}}}),
        encoding="utf-8",
    )
    tampered = manager.get(plugin["id"])

    assert tampered["load_status"] == "invalid"
    assert "ENV_VAR" in tampered["load_error"]
    assert tampered["effective_enabled"] is False

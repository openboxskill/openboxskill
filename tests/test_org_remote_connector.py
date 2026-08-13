"""Encrypted remote org connector: wire confidentiality, fail-closed, retry."""

from __future__ import annotations

import json
import socket
import threading
from base64 import b64encode
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from capabilities.hooks import HookManager
from capabilities.org_audit import EVENT_FIELD_WHITELIST, OrgAuditService
from capabilities.org_policy import OrgPolicyError, OrgPolicyStore, sign_policy_package
from capabilities.org_remote import (
    OrgRemoteError,
    RemoteAuditTransport,
    RemotePolicyFetcher,
    build_org_remote_transport,
    decrypt_batch,
    encrypt_ack,
)
from capabilities.plugins import PluginManager
from config.settings import Settings

NOW = datetime.now(UTC)


def _ed25519_keypair():
    private = Ed25519PrivateKey.generate()
    public = b64encode(
        private.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    ).decode("ascii")
    return private, public


def _x25519_public(private: X25519PrivateKey) -> str:
    return b64encode(private.public_key().public_bytes_raw()).decode("ascii")


def _envelope(private, *, revision=1, not_after=None, org_id="acme"):
    return sign_policy_package(
        {
            "org_id": org_id,
            "revision": revision,
            "not_before": (NOW - timedelta(days=1)).isoformat(),
            "not_after": (not_after or NOW + timedelta(hours=1)).isoformat(),
            "selectors": {"host_ids": [], "project_keys": []},
            "policy": {},
            "approvals": None,
            "plugin_policy": None,
        },
        private,
    )


class _OrgEndpoint(BaseHTTPRequestHandler):
    """Receiver with the org private key; records exactly what hit the wire."""

    def log_message(self, *args):
        return

    def _send(self, code: int, body: bytes) -> None:
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:
        state = self.server.state
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if self.path != "/audit":
            self._send(404, b"{}")
            return
        state["captured"].append(body)
        candidate = body
        if state.get("tamper"):
            payload = json.loads(body)
            ciphertext = payload["ciphertext"]
            flipped = "A" if ciphertext[0] != "A" else "B"
            payload["ciphertext"] = flipped + ciphertext[1:]
            candidate = json.dumps(payload).encode()
        try:
            events, key = decrypt_batch(candidate, state["private_key"])
        except OrgRemoteError:
            self._send(400, b"{}")
            return
        accepted = []
        for event in events:
            idempotency_key = event["idempotency_key"]
            # Receiver-side idempotency: redelivery never duplicates storage.
            state["events"].setdefault(idempotency_key, event)
            accepted.append(idempotency_key)
        if state.get("drop_ack_once"):
            state["drop_ack_once"] = False
            self._send(500, b"{}")
            return
        self._send(200, json.dumps(encrypt_ack(key, accepted)).encode())

    def do_GET(self) -> None:
        state = self.server.state
        envelope = state.get("policy_envelope")
        if not self.path.startswith("/policy") or envelope is None:
            self._send(404, b"{}")
            return
        self._send(200, json.dumps(envelope).encode())


@pytest.fixture
def org_server():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _OrgEndpoint)
    server.state = {
        "private_key": X25519PrivateKey.generate(),
        "captured": [],
        "events": {},
        "policy_envelope": None,
        "tamper": False,
        "drop_ack_once": False,
    }
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.shutdown()
    server.server_close()
    thread.join(timeout=5)


def _base_url(server) -> str:
    host, port = server.server_address[:2]
    return f"http://{host}:{port}"


def _transport(server) -> RemoteAuditTransport:
    return RemoteAuditTransport(
        _base_url(server),
        recipient_public_key=_x25519_public(server.state["private_key"]),
        timeout=5.0,
    )


def _closed_port() -> int:
    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    return port


def _managers(tmp_path: Path) -> tuple[PluginManager, HookManager, OrgPolicyStore]:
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
    )
    store = OrgPolicyStore(tmp_path / "org_policy.sqlite")
    return plugins, hooks, store


def _service(
    tmp_path: Path,
    plugins: PluginManager,
    hooks: HookManager,
    store: OrgPolicyStore,
    **kwargs,
) -> OrgAuditService:
    return OrgAuditService(
        tmp_path / "org_audit.sqlite",
        plugin_database=plugins.database,
        hook_database=hooks.database,
        policy_store=store,
        host_id="host-1",
        project_key_resolver=lambda: "project-key-1",
        **kwargs,
    )


def test_remote_delivery_round_trip_and_wire_is_unreadable(tmp_path, org_server):
    plugins, hooks, store = _managers(tmp_path)
    plugins.add_publisher("publisher-one", b64encode(b"x" * 32).decode())
    service = _service(tmp_path, plugins, hooks, store, transport=_transport(org_server))

    result = service.sync()

    assert result["delivered"] == 1
    assert result["synced"] == 1
    assert result["pending"] == 0
    # The captured request body must not expose any whitelisted plaintext.
    captured = org_server.state["captured"]
    assert len(captured) == 1
    wire = captured[0]
    assert b"host-1" not in wire
    assert b"project-key-1" not in wire
    assert b"publisher-one" not in wire
    assert b"idempotency_key" not in wire
    # The receiver with the right key gets exactly the whitelisted fields.
    received = list(org_server.state["events"].values())
    assert len(received) == 1
    assert set(received[0]) <= EVENT_FIELD_WHITELIST
    assert received[0]["host_id"] == "host-1"
    assert received[0]["project_key"] == "project-key-1"
    assert received[0]["event_type"] == "publisher_add"


def test_wrong_recipient_key_fails_closed_without_state_change(tmp_path, org_server):
    plugins, hooks, store = _managers(tmp_path)
    plugins.add_publisher("publisher-one", b64encode(b"x" * 32).decode())
    stranger = X25519PrivateKey.generate()
    transport = RemoteAuditTransport(
        _base_url(org_server), recipient_public_key=_x25519_public(stranger)
    )
    service = _service(tmp_path, plugins, hooks, store, transport=transport)

    result = service.sync()

    assert result["delivery_error"] == "OrgRemoteError"
    assert result["pending"] == 1
    assert result["synced"] == 0
    assert org_server.state["events"] == {}
    # The outbox row is untouched: the event is still queued for retry.
    assert len(service.pending_events()) == 1


def test_tampered_ciphertext_fails_closed_without_state_change(tmp_path, org_server):
    plugins, hooks, store = _managers(tmp_path)
    plugins.add_publisher("publisher-one", b64encode(b"x" * 32).decode())
    org_server.state["tamper"] = True
    service = _service(tmp_path, plugins, hooks, store, transport=_transport(org_server))

    result = service.sync()

    assert result["delivery_error"] == "OrgRemoteError"
    assert result["pending"] == 1
    assert result["synced"] == 0
    assert org_server.state["events"] == {}


def test_endpoint_down_keeps_outbox_and_retry_succeeds_later(tmp_path, org_server):
    plugins, hooks, store = _managers(tmp_path)
    plugins.add_publisher("publisher-one", b64encode(b"x" * 32).decode())
    down = RemoteAuditTransport(
        f"http://127.0.0.1:{_closed_port()}",
        recipient_public_key=_x25519_public(X25519PrivateKey.generate()),
        timeout=2.0,
    )
    service = _service(tmp_path, plugins, hooks, store, transport=down)

    outage = service.sync()

    assert outage["delivery_error"] == "OrgRemoteError"
    assert outage["pending"] == 1
    assert outage["synced"] == 0
    # Approved local flows are unaffected by the remote outage.
    plugins.add_publisher("publisher-two", b64encode(b"y" * 32).decode())
    assert plugins.publishers()[1]["label"] == "publisher-two"

    # Endpoint comes back; the same outbox database retries and succeeds.
    recovered = _service(tmp_path, plugins, hooks, store, transport=_transport(org_server))
    result = recovered.sync()
    assert result["delivered"] == 2
    assert result["synced"] == 2
    assert result["pending"] == 0
    assert len(org_server.state["events"]) == 2


def test_idempotent_redelivery_after_lost_ack(tmp_path, org_server):
    plugins, hooks, store = _managers(tmp_path)
    plugins.add_publisher("publisher-one", b64encode(b"x" * 32).decode())
    org_server.state["drop_ack_once"] = True
    service = _service(tmp_path, plugins, hooks, store, transport=_transport(org_server))

    first = service.sync()
    assert first["delivery_error"] == "OrgRemoteError"
    assert first["pending"] == 1
    # The receiver already stored the event; the ack was lost on the wire.
    assert len(org_server.state["events"]) == 1

    second = service.sync()
    assert second["delivered"] == 1
    assert second["synced"] == 1
    # Redelivery carried the same idempotency key and did not duplicate.
    assert len(org_server.state["captured"]) == 2
    assert len(org_server.state["events"]) == 1


def test_out_of_whitelist_event_is_never_sent(tmp_path, org_server):
    transport = _transport(org_server)
    event = {
        "schema": 1,
        "kind": "plugin",
        "idempotency_key": "k" * 64,
        "secret_payload": "must never leave the host",
    }
    with pytest.raises(OrgRemoteError):
        transport.deliver([event])
    assert org_server.state["captured"] == []


def test_policy_fetch_imports_through_existing_signed_path(tmp_path, org_server):
    private, public = _ed25519_keypair()
    _, _, store = _managers(tmp_path)
    store.add_key("acme", public)
    fetcher = RemotePolicyFetcher(_base_url(org_server), org_id="acme", timeout=5.0)

    org_server.state["policy_envelope"] = _envelope(private, revision=1)
    assert fetcher.fetch_and_import(store)["status"] == "applied"
    org_server.state["policy_envelope"] = _envelope(private, revision=2)
    assert fetcher.fetch_and_import(store)["revision"] == 2

    # The wire never bypasses verification: regression, tampering, expiry.
    org_server.state["policy_envelope"] = _envelope(private, revision=1)
    assert fetcher.fetch_and_import(store)["reason"] == "revision_regressed"
    tampered = _envelope(private, revision=3)
    tampered["policy"] = {"max_command_mode": "off"}
    org_server.state["policy_envelope"] = tampered
    assert fetcher.fetch_and_import(store)["reason"] == "bad_signature"
    org_server.state["policy_envelope"] = _envelope(
        private, revision=3, not_after=NOW - timedelta(hours=1)
    )
    assert fetcher.fetch_and_import(store)["reason"] == "expired"
    # The last verified package (revision 2) is still the one in effect.
    layers = store.layers()
    assert layers[0]["revision"] == 2
    assert layers[0]["status"] == "active"
    assert layers[0]["source"] == "remote"


def test_policy_fetch_endpoint_down_raises_without_touching_store(tmp_path):
    _, _, store = _managers(tmp_path)
    fetcher = RemotePolicyFetcher(
        f"http://127.0.0.1:{_closed_port()}", org_id="acme", timeout=2.0
    )

    with pytest.raises(OrgPolicyError):
        fetcher.fetch_envelope()
    assert store.layers() == []


def test_remote_transport_status_is_value_free(tmp_path, org_server):
    transport = _transport(org_server)
    status = transport.status()
    assert status["kind"] == "remote_https"
    assert status["base_url"] == _base_url(org_server)
    assert len(status["recipient_key_id"]) == 16
    assert set(status) == {
        "kind",
        "base_url",
        "recipient_key_id",
        "timeout_seconds",
        "max_batch_bytes",
    }


def test_build_org_remote_transport_defaults_disabled_and_fail_closed(org_server):
    assert build_org_remote_transport(Settings(_env_file=None)) is None
    enabled_no_key = Settings(
        _env_file=None, org_remote_enabled=True, org_remote_base_url="https://org.example"
    )
    assert build_org_remote_transport(enabled_no_key) is None
    enabled_bad_key = Settings(
        _env_file=None,
        org_remote_enabled=True,
        org_remote_base_url="https://org.example",
        org_remote_recipient_public_key="not-base64!!",
    )
    assert build_org_remote_transport(enabled_bad_key) is None
    configured = Settings(
        _env_file=None,
        org_remote_enabled=True,
        org_remote_base_url=_base_url(org_server),
        org_remote_recipient_public_key=_x25519_public(
            org_server.state["private_key"]
        ),
    )
    transport = build_org_remote_transport(configured)
    assert isinstance(transport, RemoteAuditTransport)
    assert transport.status()["base_url"] == _base_url(org_server)


def test_non_https_endpoint_is_rejected_off_loopback():
    with pytest.raises(OrgRemoteError):
        RemoteAuditTransport(
            "http://org.example",
            recipient_public_key=_x25519_public(X25519PrivateKey.generate()),
        )


def test_remote_status_endpoint_is_read_only(tmp_path, org_server):
    from fastapi.testclient import TestClient

    from capabilities.manager import CapabilityManager
    from web.app import create_app

    manager = CapabilityManager(
        tmp_path / "capabilities.json",
        runtime_workspace=tmp_path,
        skill_roots=[],
        plugin_roots=[],
        managed_plugin_root=tmp_path / "managed",
        org_policy_db=tmp_path / "org_policy.sqlite",
        org_host_id="host-1",
        org_audit_transport=_transport(org_server),
    )
    settings = Settings(
        _env_file=None,
        checkpoint_enabled=False,
        org_remote_enabled=True,
        org_remote_base_url=_base_url(org_server),
        org_remote_recipient_public_key=_x25519_public(
            org_server.state["private_key"]
        ),
    )
    client = TestClient(create_app(settings, capability_manager=manager))

    view = client.get("/api/org-policy/remote")

    assert view.status_code == 200
    body = view.json()
    assert body["enabled"] is True
    assert body["editable"] is False
    assert body["transport"]["kind"] == "remote_https"
    assert body["transport"]["base_url"] == _base_url(org_server)

    disabled = TestClient(
        create_app(
            Settings(_env_file=None, checkpoint_enabled=False),
            capability_manager=CapabilityManager(
                tmp_path / "plain" / "capabilities.json",
                runtime_workspace=tmp_path,
                skill_roots=[],
                plugin_roots=[],
                managed_plugin_root=tmp_path / "plain" / "managed",
                org_policy_db=tmp_path / "plain" / "org_policy.sqlite",
            ),
        )
    )
    plain = disabled.get("/api/org-policy/remote")
    assert plain.status_code == 200
    assert plain.json() == {"enabled": False, "transport": None, "editable": False}

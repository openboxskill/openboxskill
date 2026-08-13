"""Organization audit outbox: whitelist, bounds, idempotency, expiry behavior."""

from __future__ import annotations

import json
import sqlite3
from base64 import b64encode
from datetime import UTC, datetime, timedelta
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from capabilities.hooks import HookManager
from capabilities.org_audit import (
    EVENT_FIELD_WHITELIST,
    LocalFileAuditTransport,
    OrgAuditService,
)
from capabilities.org_policy import OrgPolicyStore, sign_policy_package
from capabilities.plugins import PluginManager

NOW = datetime.now(UTC)


def _keypair():
    private = Ed25519PrivateKey.generate()
    public = b64encode(
        private.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    ).decode("ascii")
    return private, public


def _envelope(private, *, plugin_policy, not_after=None):
    return sign_policy_package(
        {
            "org_id": "acme",
            "revision": 1,
            "not_before": (NOW - timedelta(days=1)).isoformat(),
            "not_after": (not_after or NOW + timedelta(hours=1)).isoformat(),
            "selectors": {"host_ids": [], "project_keys": []},
            "policy": {},
            "approvals": None,
            "plugin_policy": plugin_policy,
        },
        private,
    )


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


def _insert_hook_event(
    hooks: HookManager, event_id: str, *, duration_ms: int = 42
) -> None:
    connection = sqlite3.connect(hooks.database, timeout=30)
    try:
        connection.execute(
            "INSERT INTO hook_events (event_id, hook_id, plugin_id, "
            "definition_hash, hook_event, outcome, duration_ms, exit_code, "
            "timed_out, input_sha256, output_sha256, created_at, execution_kind) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                event_id,
                "hook_" + event_id,
                "plugin-1",
                "d" * 64,
                "PreToolUse",
                "succeeded",
                duration_ms,
                0,
                0,
                "a" * 64,
                "b" * 64,
                f"2026-08-01T00:00:{event_id[-2:]}Z",
                "lifecycle",
            ),
        )
        connection.commit()
    finally:
        connection.close()


def test_collect_enqueues_value_free_whitelisted_events(tmp_path):
    plugins, hooks, store = _managers(tmp_path)
    plugins.add_publisher("publisher-one", b64encode(b"x" * 32).decode())
    _insert_hook_event(hooks, "evt_0000000001", duration_ms=42)
    _insert_hook_event(hooks, "evt_0000000002", duration_ms=60_000)
    service = _service(tmp_path, plugins, hooks, store)

    enqueued = service.collect()

    assert enqueued == 3
    events = service.pending_events()
    assert len(events) == 3
    for event in events:
        assert set(event) <= EVENT_FIELD_WHITELIST
        assert event["host_id"] == "host-1"
        assert event["project_key"] == "project-key-1"
        raw = json.dumps(event)
        assert str(tmp_path) not in raw
        assert "publisher-one" not in raw
    hook_events = [event for event in events if event["kind"] == "hook"]
    buckets = {event["duration_bucket"] for event in hook_events}
    assert buckets == {"lt_100ms", "gte_10s"}
    plugin_events = [event for event in events if event["kind"] == "plugin"]
    assert plugin_events[0]["event_type"] == "publisher_add"
    assert plugin_events[0]["result_code"] == "recorded"


def test_collect_is_idempotent_across_restart(tmp_path):
    plugins, hooks, store = _managers(tmp_path)
    plugins.add_publisher("publisher-one", b64encode(b"x" * 32).decode())
    service = _service(tmp_path, plugins, hooks, store)
    assert service.collect() == 1
    assert service.collect() == 0

    # Crash/restart: a fresh service on the same database keeps the outbox and
    # the watermark, so nothing is duplicated or lost.
    restarted = _service(tmp_path, plugins, hooks, store)
    assert restarted.collect() == 0
    status = restarted.status()
    assert status["pending"] == 1
    keys_first = {
        event["idempotency_key"] for event in service.pending_events()
    }
    keys_restart = {
        event["idempotency_key"] for event in restarted.pending_events()
    }
    assert keys_first == keys_restart


def test_outbox_is_bounded_and_drops_oldest_pending(tmp_path):
    plugins, hooks, store = _managers(tmp_path)
    for index in range(15):
        _insert_hook_event(hooks, f"evt_{index:010d}")
    service = _service(tmp_path, plugins, hooks, store, max_events=10)
    service.collect()
    bounds = service.enforce_bounds()

    assert bounds["dropped_pending"] == 5
    status = service.status()
    assert status["pending"] == 10
    assert status["dropped_pending"] == 5
    remaining = {event["stable_id"] for event in service.pending_events()}
    assert "hook_evt_0000000000" not in remaining
    assert "hook_evt_0000000014" in remaining


def test_delivery_success_marks_synced_and_file_transport_writes_jsonl(tmp_path):
    plugins, hooks, store = _managers(tmp_path)
    plugins.add_publisher("publisher-one", b64encode(b"x" * 32).decode())
    sink = tmp_path / "delivered" / "audit.jsonl"
    transport = LocalFileAuditTransport(sink, allowed_root=tmp_path)
    service = _service(tmp_path, plugins, hooks, store, transport=transport)

    result = service.sync()

    assert result["delivered"] == 1
    assert result["synced"] == 1
    assert result["pending"] == 0
    lines = sink.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 1
    uploaded = json.loads(lines[0])
    assert set(uploaded) <= EVENT_FIELD_WHITELIST


def test_transport_outage_never_raises_and_keeps_events_pending(tmp_path):
    plugins, hooks, store = _managers(tmp_path)
    plugins.add_publisher("publisher-one", b64encode(b"x" * 32).decode())

    class DownTransport:
        def deliver(self, events):
            raise ConnectionError("org endpoint unavailable")

    service = _service(tmp_path, plugins, hooks, store, transport=DownTransport())
    result = service.sync()

    assert result["delivery_error"] == "ConnectionError"
    assert result["pending"] == 1
    assert result["synced"] == 0
    # A second attempt also fails cleanly; the local event stays queued.
    again = service.sync()
    assert again["pending"] == 1
    # Approved local flows are unaffected by the outage.
    plugins.add_publisher("publisher-two", b64encode(b"y" * 32).decode())
    assert plugins.publishers()[1]["label"] == "publisher-two"


def test_transport_outside_authorized_root_is_contained(tmp_path):
    plugins, hooks, store = _managers(tmp_path)
    plugins.add_publisher("publisher-one", b64encode(b"x" * 32).decode())
    outside = tmp_path / "elsewhere" / ".." / "escape.jsonl"
    transport = LocalFileAuditTransport(
        outside.resolve(), allowed_root=tmp_path / "authorized"
    )
    service = _service(tmp_path, plugins, hooks, store, transport=transport)
    result = service.sync()
    assert result["delivery_error"] == "PermissionError"
    assert result["pending"] == 1


def test_expired_policy_continue_local_holds_delivery_but_keeps_collecting(
    tmp_path,
):
    plugins, hooks, store = _managers(tmp_path)
    private, public = _keypair()
    store.add_key("acme", public)
    store.import_envelope(
        _envelope(private, plugin_policy={"audit_expired": "continue_local"})
    )
    plugins.add_publisher("publisher-one", b64encode(b"x" * 32).decode())

    class RecordingTransport:
        def __init__(self):
            self.batches = []

        def deliver(self, events):
            self.batches.append(events)
            return [event["idempotency_key"] for event in events]

    transport = RecordingTransport()
    later = NOW + timedelta(hours=2)
    service = _service(
        tmp_path,
        plugins,
        hooks,
        store,
        transport=transport,
        now_provider=lambda: later,
    )
    result = service.sync()

    assert result["delivery_held"] is True
    assert transport.batches == []
    assert result["pending"] == 1
    assert result["synced"] == 0


def test_expired_policy_block_new_stops_collection(tmp_path):
    plugins, hooks, store = _managers(tmp_path)
    private, public = _keypair()
    store.add_key("acme", public)
    store.import_envelope(
        _envelope(private, plugin_policy={"audit_expired": "block_new"})
    )
    plugins.add_publisher("publisher-one", b64encode(b"x" * 32).decode())
    later = NOW + timedelta(hours=2)
    service = _service(
        tmp_path, plugins, hooks, store, now_provider=lambda: later
    )

    assert service.collect() == 0
    status = service.status()
    assert status["pending"] == 0
    assert status["skipped_expired"] == 1


def test_mobile_projection_is_whitelisted(tmp_path):
    plugins, hooks, store = _managers(tmp_path)
    service = _service(tmp_path, plugins, hooks, store)
    projection = OrgAuditService.mobile_projection(service.status())
    assert set(projection) == {
        "pending",
        "synced",
        "failed",
        "dropped_pending",
        "last_sync_at",
        "transport_configured",
    }

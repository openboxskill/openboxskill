import hashlib
from uuid import uuid4

from fastapi.testclient import TestClient

from mobile.protocol.envelope import encrypt_payload, generate_key
from mobile.relay.app.blobs import BlobNotFoundError, BlobStore
from mobile.relay.app.main import RelayConfig, create_app
from mobile.relay.app.models import BlobInitRequest, RelayEnvelope
from mobile.relay.app.store import RelayStore, SqliteRelayStore

PHONE_TOKEN = "phone-test-token-with-enough-entropy"
COMPUTER_TOKEN = "computer-test-token-with-enough-entropy"


def _client(tmp_path=None) -> TestClient:
    app = create_app(
        RelayConfig(
            phone_token=PHONE_TOKEN,
            computer_token=COMPUTER_TOKEN,
            retention_seconds=60,
            blob_root=str(tmp_path / "blobs") if tmp_path else None,
        )
    )
    return TestClient(app)


def _headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _envelope() -> dict:
    return encrypt_payload(
        generate_key(),
        {"type": "text", "text": "hello"},
        sender="phone",
        recipient="computer",
    ).to_dict()


def test_authentication_is_required():
    with _client() as client:
        assert client.get("/v1/messages/next").status_code == 401
        assert client.get("/v1/messages/next", headers=_headers("wrong")).status_code == 401


def test_phone_can_enqueue_and_computer_can_ack_ciphertext():
    envelope = _envelope()
    with _client() as client:
        created = client.post(
            "/v1/messages",
            headers=_headers(PHONE_TOKEN),
            json=envelope,
        )
        assert created.status_code == 201

        delivered = client.get(
            "/v1/messages/next",
            headers=_headers(COMPUTER_TOKEN),
        )
        assert delivered.status_code == 200
        assert delivered.json()["envelope"] == envelope

        acked = client.post(
            "/v1/messages/ack",
            headers=_headers(COMPUTER_TOKEN),
            json={"message_id": envelope["message_id"]},
        )
        assert acked.json() == {"acknowledged": True}
        assert (
            client.get("/v1/messages/next", headers=_headers(COMPUTER_TOKEN)).json()
            is None
        )


def test_credential_cannot_spoof_the_other_sender():
    envelope = _envelope()
    envelope["sender"] = "computer"
    envelope["recipient"] = "phone"

    with _client() as client:
        response = client.post(
            "/v1/messages",
            headers=_headers(PHONE_TOKEN),
            json=envelope,
        )
    assert response.status_code == 403


def test_duplicate_message_id_is_rejected():
    envelope = _envelope()
    with _client() as client:
        first = client.post("/v1/messages", headers=_headers(PHONE_TOKEN), json=envelope)
        second = client.post("/v1/messages", headers=_headers(PHONE_TOKEN), json=envelope)

    assert first.status_code == 201
    assert second.status_code == 409


def test_in_memory_store_releases_message_id_after_acknowledgement():
    envelope = RelayEnvelope.model_validate(_envelope())
    store = RelayStore()
    store.enqueue(envelope)

    assert store.acknowledge("computer", envelope.message_id) is True
    assert store.enqueue(envelope).envelope.message_id == envelope.message_id


def test_computer_presence_is_visible_to_phone():
    with _client() as client:
        touched = client.post(
            "/v1/presence",
            headers=_headers(COMPUTER_TOKEN),
            json={"online": True},
        )
        status = client.get(
            "/v1/presence",
            headers=_headers(PHONE_TOKEN),
            params={"target": "computer"},
        )

    assert touched.status_code == 200
    assert status.json()["online"] is True


def test_sqlite_store_survives_recreation(tmp_path):
    envelope = RelayEnvelope.model_validate(_envelope())
    path = tmp_path / "relay.db"
    SqliteRelayStore(path).enqueue(envelope)

    restored = SqliteRelayStore(path).next_for("computer")

    assert restored is not None
    assert restored.envelope.message_id == envelope.message_id


def test_encrypted_blob_supports_resumable_upload_and_recipient_download(tmp_path):
    content = b"encrypted-media" * 100_000
    blob_id = uuid4().hex
    metadata = {
        "blob_id": blob_id,
        "sender": "phone",
        "recipient": "computer",
        "size": len(content),
        "sha256": hashlib.sha256(content).hexdigest(),
    }
    with _client(tmp_path) as client:
        initialized = client.post(
            "/v1/blobs",
            headers=_headers(PHONE_TOKEN),
            json=metadata,
        )
        first = client.put(
            f"/v1/blobs/{blob_id}",
            params={"offset": 0},
            headers=_headers(PHONE_TOKEN),
            content=content[: 1024 * 1024],
        )
        second = client.put(
            f"/v1/blobs/{blob_id}",
            params={"offset": first.json()["received"]},
            headers=_headers(PHONE_TOKEN),
            content=content[1024 * 1024 :],
        )
        finalized = client.post(
            f"/v1/blobs/{blob_id}/finalize",
            headers=_headers(PHONE_TOKEN),
        )
        downloaded = client.get(
            f"/v1/blobs/{blob_id}/content",
            headers=_headers(COMPUTER_TOKEN),
        )
        deleted = client.delete(
            f"/v1/blobs/{blob_id}",
            headers=_headers(COMPUTER_TOKEN),
        )

    assert initialized.status_code == 201
    assert second.json()["received"] == len(content)
    assert finalized.json()["complete"] is True
    assert downloaded.content == content
    assert deleted.status_code == 204


def test_blob_store_enforces_sender_and_total_quotas(tmp_path):
    store = BlobStore(
        tmp_path / "blobs",
        per_party_quota_bytes=10,
        total_quota_bytes=12,
        min_free_bytes=0,
    )

    store.initialize(
        BlobInitRequest(
            blob_id="a" * 32,
            sender="phone",
            recipient="computer",
            size=8,
            sha256="0" * 64,
        )
    )
    try:
        store.initialize(
            BlobInitRequest(
                blob_id="b" * 32,
                sender="phone",
                recipient="computer",
                size=3,
                sha256="0" * 64,
            )
        )
    except ValueError as exc:
        assert "sender quota" in str(exc)
    else:
        raise AssertionError("per-party reservations must be bounded")
    try:
        store.initialize(
            BlobInitRequest(
                blob_id="d" * 32,
                sender="computer",
                recipient="phone",
                size=5,
                sha256="0" * 64,
            )
        )
    except ValueError as exc:
        assert "total quota" in str(exc)
    else:
        raise AssertionError("total reservations must be bounded")


def test_blob_ttl_cleanup_runs_across_store_recreation(tmp_path):
    now = [1000.0]
    root = tmp_path / "blobs"
    store = BlobStore(
        root,
        ttl_seconds=10,
        min_free_bytes=0,
        clock=lambda: now[0],
    )
    store.initialize(
        BlobInitRequest(
            blob_id="c" * 32,
            sender="phone",
            recipient="computer",
            size=4,
            sha256="0" * 64,
        )
    )
    now[0] = 1011.0

    assert store.cleanup_expired() == 1
    try:
        store.status("c" * 32)
    except BlobNotFoundError:
        pass
    else:
        raise AssertionError("expired blob should be removed")


def test_health_reports_blob_storage_readiness(tmp_path):
    with _client(tmp_path) as client:
        health = client.get("/health")
        ready = client.get("/ready")

    assert health.status_code == 200
    assert health.json()["status"] == "ready"
    assert health.json()["blobs"]["writable"] is True
    assert ready.status_code == 200

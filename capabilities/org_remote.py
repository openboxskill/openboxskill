"""Encrypted remote connector for organization audit and policy distribution.

Closes the task-04/09 gap: the audit outbox and the policy store previously
only shipped local-file transports behind reserved Protocols. This module
adds a fail-closed remote connector:

- ``RemoteAuditTransport`` implements ``OrgAuditTransport`` and POSTs drained,
  already-whitelisted outbox events to a configured endpoint. Confidentiality
  does not rely on TLS alone: every batch is sealed with ephemeral X25519 ->
  HKDF-SHA256 -> AES-256-GCM for a recipient key pinned by configuration
  (never read from the wire), so payloads stay unreadable even on a plaintext
  local channel.
- ``RemotePolicyFetcher`` implements ``OrgPolicyTransport`` and GETs signed
  policy envelopes from the same endpoint, then hands them to the existing
  ``OrgPolicyStore.import_envelope`` path. Signature, revision, and expiry
  checks are unchanged; the wire can never bypass verification.

Every outbox guarantee is preserved: events outside the hard whitelist are an
error and are never sent, idempotency keys drive mark-and-retry ack semantics
(acks for unknown keys are ignored), and any transport failure raises into
``OrgAuditService.sync``, which records it on the outbox row without blocking
approved local flows.
"""

from __future__ import annotations

import hashlib
import json
import os
import urllib.error
import urllib.request
from base64 import b64decode, b64encode
from binascii import Error as Base64Error
from typing import Any
from urllib.parse import urlencode, urlparse

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.asymmetric.x25519 import (
    X25519PrivateKey,
    X25519PublicKey,
)
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from capabilities.org_audit import EVENT_FIELD_WHITELIST
from capabilities.org_policy import OrgPolicyError, OrgPolicyStore, canonical_json

REMOTE_SCHEMA = 1
AUDIT_BATCH_KIND = "org-audit-batch"
HKDF_INFO = b"bigbox-org-remote-v1"
MAX_REMOTE_BATCH_BYTES = 1024 * 1024
MAX_REMOTE_RESPONSE_BYTES = 256 * 1024
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


class OrgRemoteError(RuntimeError):
    """Remote connector failure; callers mark-and-retry, never block locally."""


def decode_recipient_public_key(value: str) -> bytes:
    """Pinned org recipient key from config/policy trust — never from the wire."""
    try:
        raw = b64decode(str(value).strip(), validate=True)
    except (ValueError, Base64Error) as exc:
        raise OrgRemoteError("Org remote recipient key is not base64") from exc
    if len(raw) != 32:
        raise OrgRemoteError("Org remote recipient key must be X25519 (32 bytes)")
    return raw


def _b64(raw: bytes) -> str:
    return b64encode(raw).decode("ascii")


def _unb64(value: Any, field: str) -> bytes:
    try:
        return b64decode(str(value or ""), validate=True)
    except (ValueError, Base64Error) as exc:
        raise OrgRemoteError(f"Org remote payload field {field} is not base64") from exc


def _channel_key(shared: bytes) -> bytes:
    return HKDF(algorithm=SHA256(), length=32, salt=None, info=HKDF_INFO).derive(shared)


def _validate_base_url(base_url: str) -> str:
    """HTTPS required; plain HTTP is only acceptable for loopback test servers."""
    parsed = urlparse(str(base_url or "").strip())
    host = parsed.hostname or ""
    if parsed.scheme == "https" and host:
        return base_url.strip().rstrip("/")
    if parsed.scheme == "http" and host in _LOOPBACK_HOSTS:
        return base_url.strip().rstrip("/")
    raise OrgRemoteError(
        "Org remote endpoint must be HTTPS (plain HTTP allowed on loopback only)"
    )


def encrypt_batch(
    events: list[dict[str, Any]], recipient_public: bytes
) -> tuple[dict[str, Any], bytes]:
    """Seal one batch for the pinned recipient; returns (body, channel key)."""
    ephemeral = X25519PrivateKey.generate()
    shared = ephemeral.exchange(X25519PublicKey.from_public_bytes(recipient_public))
    key = _channel_key(shared)
    nonce = os.urandom(12)
    ciphertext = AESGCM(key).encrypt(nonce, canonical_json({"events": events}), None)
    body = {
        "schema": REMOTE_SCHEMA,
        "kind": AUDIT_BATCH_KIND,
        "ephemeral_public": _b64(
            ephemeral.public_key().public_bytes_raw()
        ),
        "nonce": _b64(nonce),
        "ciphertext": _b64(ciphertext),
    }
    return body, key


def decrypt_batch(
    body: bytes, recipient_private: X25519PrivateKey
) -> tuple[list[dict[str, Any]], bytes]:
    """Receiver side: open a batch and re-check the whitelist; returns (events, key)."""
    try:
        payload = json.loads(body)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise OrgRemoteError("Org remote batch is not JSON") from exc
    if not isinstance(payload, dict) or payload.get("schema") != REMOTE_SCHEMA:
        raise OrgRemoteError("Org remote batch has an unsupported schema")
    if payload.get("kind") != AUDIT_BATCH_KIND:
        raise OrgRemoteError("Org remote batch has an unsupported kind")
    ephemeral_public = _unb64(payload.get("ephemeral_public"), "ephemeral_public")
    if len(ephemeral_public) != 32:
        raise OrgRemoteError("Org remote ephemeral key must be X25519")
    shared = recipient_private.exchange(
        X25519PublicKey.from_public_bytes(ephemeral_public)
    )
    key = _channel_key(shared)
    try:
        plaintext = AESGCM(key).decrypt(
            _unb64(payload.get("nonce"), "nonce"),
            _unb64(payload.get("ciphertext"), "ciphertext"),
            None,
        )
    except InvalidTag as exc:
        raise OrgRemoteError("Org remote batch failed authentication") from exc
    try:
        events = json.loads(plaintext).get("events")
    except (UnicodeDecodeError, json.JSONDecodeError, AttributeError) as exc:
        raise OrgRemoteError("Org remote batch plaintext is invalid") from exc
    if not isinstance(events, list):
        raise OrgRemoteError("Org remote batch events must be a list")
    for event in events:
        if not isinstance(event, dict):
            raise OrgRemoteError("Org remote batch events must be objects")
        unknown = set(event) - EVENT_FIELD_WHITELIST
        if unknown:
            raise OrgRemoteError(f"Audit event escapes field whitelist: {unknown}")
    return events, key


def encrypt_ack(key: bytes, accepted: list[str]) -> dict[str, Any]:
    """Receiver side: seal the accepted idempotency keys on the same channel."""
    nonce = os.urandom(12)
    return {
        "schema": REMOTE_SCHEMA,
        "nonce": _b64(nonce),
        "ciphertext": _b64(
            AESGCM(key).encrypt(nonce, canonical_json({"accepted": accepted}), None)
        ),
    }


def decrypt_ack(key: bytes, body: bytes) -> list[str]:
    """Sender side: open the ack; tampering or a wrong key fails closed."""
    try:
        payload = json.loads(body)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise OrgRemoteError("Org remote ack is not JSON") from exc
    if not isinstance(payload, dict) or payload.get("schema") != REMOTE_SCHEMA:
        raise OrgRemoteError("Org remote ack has an unsupported schema")
    try:
        plaintext = AESGCM(key).decrypt(
            _unb64(payload.get("nonce"), "nonce"),
            _unb64(payload.get("ciphertext"), "ciphertext"),
            None,
        )
    except InvalidTag as exc:
        raise OrgRemoteError("Org remote ack failed authentication") from exc
    try:
        accepted = json.loads(plaintext).get("accepted")
    except (UnicodeDecodeError, json.JSONDecodeError, AttributeError) as exc:
        raise OrgRemoteError("Org remote ack plaintext is invalid") from exc
    if not isinstance(accepted, list):
        raise OrgRemoteError("Org remote ack accepted list is invalid")
    return [str(item)[:128] for item in accepted][:10_000]


class RemoteAuditTransport:
    """Deliver outbox batches to a pinned-key endpoint; mark-and-retry safe."""

    def __init__(
        self,
        base_url: str,
        *,
        recipient_public_key: str,
        timeout: float = 10.0,
        max_batch_bytes: int = MAX_REMOTE_BATCH_BYTES,
    ) -> None:
        self.base_url = _validate_base_url(base_url)
        self.recipient_public = decode_recipient_public_key(recipient_public_key)
        self.timeout = max(1.0, min(float(timeout), 60.0))
        self.max_batch_bytes = max(1_024, int(max_batch_bytes))

    def _post(self, url: str, body: dict[str, Any]) -> bytes:
        request = urllib.request.Request(
            url,
            data=canonical_json(body),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                payload = response.read(MAX_REMOTE_RESPONSE_BYTES + 1)
        except urllib.error.HTTPError as exc:
            raise OrgRemoteError(f"Org remote endpoint returned HTTP {exc.code}") from exc
        except (urllib.error.URLError, OSError) as exc:
            raise OrgRemoteError("Org remote endpoint is unreachable") from exc
        if len(payload) > MAX_REMOTE_RESPONSE_BYTES:
            raise OrgRemoteError("Org remote response exceeds the byte cap")
        return payload

    def deliver(self, events: list[dict[str, Any]]) -> list[str]:
        """Send one batch; returns only acked keys that were actually sent."""
        for event in events:
            unknown = set(event) - EVENT_FIELD_WHITELIST
            if unknown:
                # Hard whitelist: out-of-whitelist is an error, never sent.
                raise OrgRemoteError(f"Audit event escapes field whitelist: {unknown}")
            if not event.get("idempotency_key"):
                raise OrgRemoteError("Audit event is missing its idempotency key")
        plaintext = canonical_json({"events": events})
        if len(plaintext) > self.max_batch_bytes:
            raise OrgRemoteError("Audit batch exceeds the remote byte cap")
        body, key = encrypt_batch(events, self.recipient_public)
        raw = self._post(f"{self.base_url}/audit", body)
        accepted = set(decrypt_ack(key, raw))
        return [
            event["idempotency_key"]
            for event in events
            if event["idempotency_key"] in accepted
        ]

    def status(self) -> dict[str, Any]:
        """Read-only, value-free connector view for the management surface."""
        return {
            "kind": "remote_https",
            "base_url": self.base_url,
            "recipient_key_id": hashlib.sha256(self.recipient_public).hexdigest()[:16],
            "timeout_seconds": self.timeout,
            "max_batch_bytes": self.max_batch_bytes,
        }


class RemotePolicyFetcher:
    """Thin fetch+import: the signed envelope still goes through import_envelope."""

    def __init__(
        self, base_url: str, *, org_id: str | None = None, timeout: float = 10.0
    ) -> None:
        self.base_url = _validate_base_url(base_url)
        self.org_id = str(org_id).strip()[:120] if org_id else None
        self.timeout = max(1.0, min(float(timeout), 60.0))

    def fetch_envelope(self) -> dict[str, Any]:
        url = f"{self.base_url}/policy"
        if self.org_id:
            url += "?" + urlencode({"org_id": self.org_id})
        request = urllib.request.Request(url, method="GET")
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                payload = response.read(MAX_REMOTE_RESPONSE_BYTES + 1)
        except (urllib.error.URLError, OSError) as exc:
            raise OrgPolicyError(
                "invalid", "Organization policy endpoint is unreachable"
            ) from exc
        if len(payload) > MAX_REMOTE_RESPONSE_BYTES:
            raise OrgPolicyError(
                "invalid", "Organization policy response exceeds the byte cap"
            )
        try:
            envelope = json.loads(payload)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise OrgPolicyError(
                "invalid", "Organization policy endpoint did not return JSON"
            ) from exc
        if not isinstance(envelope, dict):
            raise OrgPolicyError(
                "invalid", "Organization policy endpoint must return an object"
            )
        return envelope

    def fetch_and_import(self, store: OrgPolicyStore) -> dict[str, Any]:
        """Feed the fetched envelope through the existing signed import path."""
        return store.import_envelope(self.fetch_envelope(), source="remote")


def build_org_remote_transport(settings: Any) -> RemoteAuditTransport | None:
    """Default-disabled factory; misconfiguration fails closed to local-only."""
    if not getattr(settings, "org_remote_enabled", False):
        return None
    base_url = getattr(settings, "org_remote_base_url", None)
    recipient_key = getattr(settings, "org_remote_recipient_public_key", None)
    if not base_url or not recipient_key:
        return None
    try:
        return RemoteAuditTransport(
            base_url,
            recipient_public_key=recipient_key,
            timeout=float(getattr(settings, "org_remote_timeout_seconds", 10.0)),
        )
    except OrgRemoteError:
        return None

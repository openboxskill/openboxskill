"""End-to-end encrypted message envelopes.

The relay validates routing metadata but never receives the AES key or plaintext.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

PROTOCOL_VERSION = 1
Party = Literal["phone", "computer"]


def _b64encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).decode("ascii").rstrip("=")


def _b64decode(value: str) -> bytes:
    padding = "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(value + padding)


@dataclass(frozen=True)
class EncryptedEnvelope:
    version: int
    message_id: str
    sender: Party
    recipient: Party
    content_type: str
    nonce: str
    ciphertext: str

    def routing_metadata(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "message_id": self.message_id,
            "sender": self.sender,
            "recipient": self.recipient,
            "content_type": self.content_type,
        }

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> EncryptedEnvelope:
        return cls(**value)


def _associated_data(metadata: dict[str, Any]) -> bytes:
    return json.dumps(
        metadata,
        ensure_ascii=True,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("ascii")


def generate_key() -> str:
    """Return one URL-safe, unpadded 256-bit AES key."""
    return _b64encode(AESGCM.generate_key(bit_length=256))


def encrypt_payload(
    key: str,
    payload: dict[str, Any],
    *,
    sender: Party,
    recipient: Party,
    content_type: str = "application/vnd.bigbox.message+json",
    message_id: str | None = None,
) -> EncryptedEnvelope:
    metadata = {
        "version": PROTOCOL_VERSION,
        "message_id": message_id or str(uuid4()),
        "sender": sender,
        "recipient": recipient,
        "content_type": content_type,
    }
    nonce = os.urandom(12)
    plaintext = json.dumps(
        payload,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    ciphertext = AESGCM(_b64decode(key)).encrypt(
        nonce,
        plaintext,
        _associated_data(metadata),
    )
    return EncryptedEnvelope(
        **metadata,
        nonce=_b64encode(nonce),
        ciphertext=_b64encode(ciphertext),
    )


def decrypt_payload(key: str, envelope: EncryptedEnvelope) -> dict[str, Any]:
    plaintext = AESGCM(_b64decode(key)).decrypt(
        _b64decode(envelope.nonce),
        _b64decode(envelope.ciphertext),
        _associated_data(envelope.routing_metadata()),
    )
    value = json.loads(plaintext.decode("utf-8"))
    if not isinstance(value, dict):
        raise TypeError("Encrypted payload must be a JSON object")
    return value


def encrypt_file(key: str, source: str | Path, destination: str | Path) -> dict[str, Any]:
    """Stream-encrypt a file and append its 16-byte GCM tag."""
    nonce = os.urandom(12)
    encryptor = Cipher(algorithms.AES(_b64decode(key)), modes.GCM(nonce)).encryptor()
    digest = hashlib.sha256()
    size = 0
    with Path(source).open("rb") as incoming, Path(destination).open("wb") as outgoing:
        for chunk in iter(lambda: incoming.read(1024 * 1024), b""):
            encrypted = encryptor.update(chunk)
            outgoing.write(encrypted)
            digest.update(encrypted)
            size += len(encrypted)
        final = encryptor.finalize()
        if final:
            outgoing.write(final)
            digest.update(final)
            size += len(final)
        outgoing.write(encryptor.tag)
        digest.update(encryptor.tag)
        size += len(encryptor.tag)
    return {
        "nonce": _b64encode(nonce),
        "sha256": digest.hexdigest(),
        "size": size,
    }


def decrypt_file(
    key: str,
    source: str | Path,
    destination: str | Path,
    nonce: str,
) -> None:
    """Stream-decrypt a file whose final 16 bytes are its GCM tag."""
    source_path = Path(source)
    encrypted_size = source_path.stat().st_size
    if encrypted_size <= 16:
        raise ValueError("Encrypted file is too small")
    with source_path.open("rb") as incoming:
        incoming.seek(encrypted_size - 16)
        tag = incoming.read(16)
        incoming.seek(0)
        decryptor = Cipher(
            algorithms.AES(_b64decode(key)),
            modes.GCM(_b64decode(nonce), tag),
        ).decryptor()
        remaining = encrypted_size - 16
        with Path(destination).open("wb") as outgoing:
            while remaining:
                chunk = incoming.read(min(1024 * 1024, remaining))
                if not chunk:
                    raise ValueError("Encrypted file ended unexpectedly")
                remaining -= len(chunk)
                outgoing.write(decryptor.update(chunk))
            outgoing.write(decryptor.finalize())

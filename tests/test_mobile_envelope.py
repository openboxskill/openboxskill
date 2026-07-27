from dataclasses import replace

import pytest
from cryptography.exceptions import InvalidTag

from mobile.protocol.envelope import (
    decrypt_file,
    decrypt_payload,
    encrypt_file,
    encrypt_payload,
    generate_key,
)


def test_envelope_round_trip_preserves_unicode_payload():
    key = generate_key()
    envelope = encrypt_payload(
        key,
        {"type": "text", "text": "你好，Bigbox"},
        sender="phone",
        recipient="computer",
    )

    assert decrypt_payload(key, envelope) == {"type": "text", "text": "你好，Bigbox"}


def test_encryption_uses_a_fresh_nonce():
    key = generate_key()
    first = encrypt_payload(key, {"text": "same"}, sender="phone", recipient="computer")
    second = encrypt_payload(key, {"text": "same"}, sender="phone", recipient="computer")

    assert first.nonce != second.nonce
    assert first.ciphertext != second.ciphertext


def test_routing_metadata_is_authenticated():
    key = generate_key()
    envelope = encrypt_payload(key, {"text": "secret"}, sender="phone", recipient="computer")

    with pytest.raises(InvalidTag):
        decrypt_payload(key, replace(envelope, recipient="phone"))


def test_ciphertext_tampering_is_rejected():
    key = generate_key()
    envelope = encrypt_payload(key, {"text": "secret"}, sender="phone", recipient="computer")
    replacement = "A" if envelope.ciphertext[-1] != "A" else "B"

    with pytest.raises(InvalidTag):
        decrypt_payload(key, replace(envelope, ciphertext=envelope.ciphertext[:-1] + replacement))


def test_large_file_stream_encryption_round_trip(tmp_path):
    key = generate_key()
    source = tmp_path / "source.bin"
    encrypted = tmp_path / "encrypted.blob"
    restored = tmp_path / "restored.bin"
    source.write_bytes(bytes(range(256)) * 10_000)

    metadata = encrypt_file(key, source, encrypted)
    decrypt_file(key, encrypted, restored, metadata["nonce"])

    assert metadata["size"] == source.stat().st_size + 16
    assert restored.read_bytes() == source.read_bytes()

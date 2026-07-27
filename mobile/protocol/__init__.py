"""Shared, versioned wire protocol for Bigbox Remote."""

from .envelope import (
    EncryptedEnvelope,
    decrypt_file,
    decrypt_payload,
    encrypt_file,
    encrypt_payload,
    generate_key,
)

__all__ = [
    "EncryptedEnvelope",
    "decrypt_file",
    "decrypt_payload",
    "encrypt_file",
    "encrypt_payload",
    "generate_key",
]

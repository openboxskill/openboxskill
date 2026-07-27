"""Relay request and response models."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, Field, model_validator

Party = Literal["phone", "computer"]


class RelayEnvelope(BaseModel):
    version: Literal[1]
    message_id: str = Field(min_length=8, max_length=128, pattern=r"^[A-Za-z0-9._-]+$")
    sender: Party
    recipient: Party
    content_type: str = Field(min_length=1, max_length=128)
    nonce: str = Field(min_length=16, max_length=64)
    ciphertext: str = Field(min_length=16, max_length=1_500_000)

    @model_validator(mode="after")
    def parties_must_differ(self) -> RelayEnvelope:
        if self.sender == self.recipient:
            raise ValueError("sender and recipient must differ")
        return self


class QueuedEnvelope(BaseModel):
    envelope: RelayEnvelope
    queued_at: datetime
    expires_at: datetime


class AckRequest(BaseModel):
    message_id: str = Field(min_length=8, max_length=128)


class PresenceRequest(BaseModel):
    online: bool = True


class PresenceResponse(BaseModel):
    party: Party
    online: bool
    last_seen: datetime | None


class BlobInitRequest(BaseModel):
    blob_id: str = Field(min_length=32, max_length=64, pattern=r"^[a-f0-9-]+$")
    sender: Party
    recipient: Party
    size: int = Field(gt=0, le=500 * 1024 * 1024)
    sha256: str = Field(min_length=64, max_length=64, pattern=r"^[a-f0-9]{64}$")

    @model_validator(mode="after")
    def blob_parties_must_differ(self) -> BlobInitRequest:
        if self.sender == self.recipient:
            raise ValueError("sender and recipient must differ")
        return self


class BlobStatus(BaseModel):
    blob_id: str
    sender: Party
    recipient: Party
    size: int
    received: int
    complete: bool


def utc_now() -> datetime:
    return datetime.now(UTC)

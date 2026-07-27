"""Bigbox ciphertext-only relay HTTP API."""

from __future__ import annotations

import hmac
import os
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, status
from fastapi.responses import FileResponse

from .blobs import BlobConflictError, BlobNotFoundError, BlobStore
from .models import (
    AckRequest,
    BlobInitRequest,
    BlobStatus,
    Party,
    PresenceRequest,
    PresenceResponse,
    QueuedEnvelope,
    RelayEnvelope,
)
from .store import DuplicateMessageError, RelayStore, SqliteRelayStore


@dataclass(frozen=True)
class RelayConfig:
    phone_token: str
    computer_token: str
    retention_seconds: int = 86_400
    database_path: str | None = None
    blob_root: str | None = None

    @classmethod
    def from_environment(cls) -> RelayConfig:
        return cls(
            phone_token=os.getenv("BIGBOX_RELAY_PHONE_TOKEN", ""),
            computer_token=os.getenv("BIGBOX_RELAY_COMPUTER_TOKEN", ""),
            retention_seconds=int(os.getenv("BIGBOX_RELAY_RETENTION_SECONDS", "86400")),
            database_path=os.getenv("BIGBOX_RELAY_DB_PATH") or None,
            blob_root=os.getenv("BIGBOX_RELAY_BLOB_ROOT") or None,
        )


def create_app(config: RelayConfig | None = None) -> FastAPI:
    config = config or RelayConfig.from_environment()
    if not config.phone_token or not config.computer_token:
        raise RuntimeError("Relay phone and computer tokens must be configured")

    app = FastAPI(title="Bigbox Relay", version="0.1.0", docs_url=None, redoc_url=None)
    app.state.config = config
    app.state.store = (
        SqliteRelayStore(
            config.database_path,
            retention_seconds=config.retention_seconds,
        )
        if config.database_path
        else RelayStore(retention_seconds=config.retention_seconds)
    )
    app.state.blobs = BlobStore(config.blob_root) if config.blob_root else None

    def authenticated_party(
        request: Request,
        authorization: Annotated[str | None, Header()] = None,
    ) -> Party:
        if not authorization or not authorization.startswith("Bearer "):
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED)
        supplied = authorization.removeprefix("Bearer ")
        expected = request.app.state.config
        if hmac.compare_digest(supplied, expected.phone_token):
            return "phone"
        if hmac.compare_digest(supplied, expected.computer_token):
            return "computer"
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED)

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/v1/messages", response_model=QueuedEnvelope, status_code=201)
    def enqueue(
        envelope: RelayEnvelope,
        request: Request,
        party: Party = Depends(authenticated_party),  # noqa: B008
    ) -> QueuedEnvelope:
        if envelope.sender != party:
            raise HTTPException(status_code=403, detail="Sender does not match credential")
        try:
            return request.app.state.store.enqueue(envelope)
        except DuplicateMessageError as exc:
            raise HTTPException(status_code=409, detail="Duplicate message ID") from exc

    @app.get("/v1/messages/next", response_model=QueuedEnvelope | None)
    def next_message(
        request: Request,
        party: Party = Depends(authenticated_party),  # noqa: B008
    ) -> QueuedEnvelope | None:
        return request.app.state.store.next_for(party)

    @app.post("/v1/messages/ack")
    def acknowledge(
        payload: AckRequest,
        request: Request,
        party: Party = Depends(authenticated_party),  # noqa: B008
    ) -> dict[str, bool]:
        acknowledged = request.app.state.store.acknowledge(party, payload.message_id)
        if not acknowledged:
            raise HTTPException(status_code=404, detail="Message not found")
        return {"acknowledged": True}

    @app.post("/v1/presence", response_model=PresenceResponse)
    def update_presence(
        payload: PresenceRequest,
        request: Request,
        party: Party = Depends(authenticated_party),  # noqa: B008
    ) -> PresenceResponse:
        last_seen = request.app.state.store.touch(party) if payload.online else None
        return PresenceResponse(party=party, online=payload.online, last_seen=last_seen)

    @app.get("/v1/presence", response_model=PresenceResponse)
    def read_presence(
        request: Request,
        target: Party = Query(),  # noqa: B008
        party: Party = Depends(authenticated_party),  # noqa: B008
    ) -> PresenceResponse:
        del party
        online, last_seen = request.app.state.store.presence(target)
        return PresenceResponse(party=target, online=online, last_seen=last_seen)

    def blob_store(request: Request) -> BlobStore:
        store = request.app.state.blobs
        if store is None:
            raise HTTPException(status_code=503, detail="Blob storage is disabled")
        return store

    @app.post("/v1/blobs", response_model=BlobStatus, status_code=201)
    def initialize_blob(
        payload: BlobInitRequest,
        request: Request,
        party: Party = Depends(authenticated_party),  # noqa: B008
    ) -> BlobStatus:
        if payload.sender != party:
            raise HTTPException(status_code=403, detail="Sender does not match credential")
        try:
            return blob_store(request).initialize(payload)
        except BlobConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.get("/v1/blobs/{blob_id}", response_model=BlobStatus)
    def blob_status(
        blob_id: str,
        request: Request,
        party: Party = Depends(authenticated_party),  # noqa: B008
    ) -> BlobStatus:
        try:
            result = blob_store(request).status(blob_id)
            if party not in {result.sender, result.recipient}:
                raise HTTPException(status_code=403)
            return result
        except BlobNotFoundError as exc:
            raise HTTPException(status_code=404, detail="Blob not found") from exc

    @app.put("/v1/blobs/{blob_id}", response_model=BlobStatus)
    async def append_blob(
        blob_id: str,
        request: Request,
        offset: int = Query(ge=0),
        party: Party = Depends(authenticated_party),  # noqa: B008
    ) -> BlobStatus:
        chunk = await request.body()
        try:
            return blob_store(request).append(blob_id, party, offset, chunk)
        except BlobNotFoundError as exc:
            raise HTTPException(status_code=404, detail="Blob not found") from exc
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except BlobConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.post("/v1/blobs/{blob_id}/finalize", response_model=BlobStatus)
    def finalize_blob(
        blob_id: str,
        request: Request,
        party: Party = Depends(authenticated_party),  # noqa: B008
    ) -> BlobStatus:
        try:
            return blob_store(request).finalize(blob_id, party)
        except BlobNotFoundError as exc:
            raise HTTPException(status_code=404, detail="Blob not found") from exc
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except BlobConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.get("/v1/blobs/{blob_id}/content")
    def download_blob(
        blob_id: str,
        request: Request,
        party: Party = Depends(authenticated_party),  # noqa: B008
    ) -> FileResponse:
        try:
            path = blob_store(request).download_path(blob_id, party)
            return FileResponse(path, media_type="application/octet-stream")
        except BlobNotFoundError as exc:
            raise HTTPException(status_code=404, detail="Blob not found") from exc
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except BlobConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.delete("/v1/blobs/{blob_id}", status_code=204)
    def delete_blob(
        blob_id: str,
        request: Request,
        party: Party = Depends(authenticated_party),  # noqa: B008
    ) -> None:
        try:
            blob_store(request).delete(blob_id, party)
        except BlobNotFoundError as exc:
            raise HTTPException(status_code=404, detail="Blob not found") from exc
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc

    return app


def app_from_environment() -> FastAPI:
    return create_app()

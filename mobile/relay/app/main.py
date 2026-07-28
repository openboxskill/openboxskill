"""Bigbox ciphertext-only relay HTTP API."""

from __future__ import annotations

import asyncio
import hmac
import os
from contextlib import asynccontextmanager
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
    blob_ttl_seconds: int = 86_400
    blob_per_party_quota_bytes: int = 1024 * 1024 * 1024
    blob_total_quota_bytes: int = 2 * 1024 * 1024 * 1024
    blob_min_free_bytes: int = 64 * 1024 * 1024
    blob_cleanup_interval_seconds: int = 60

    @classmethod
    def from_environment(cls) -> RelayConfig:
        return cls(
            phone_token=os.getenv("BIGBOX_RELAY_PHONE_TOKEN", ""),
            computer_token=os.getenv("BIGBOX_RELAY_COMPUTER_TOKEN", ""),
            retention_seconds=int(os.getenv("BIGBOX_RELAY_RETENTION_SECONDS", "86400")),
            database_path=os.getenv("BIGBOX_RELAY_DB_PATH") or None,
            blob_root=os.getenv("BIGBOX_RELAY_BLOB_ROOT") or None,
            blob_ttl_seconds=int(
                os.getenv("BIGBOX_RELAY_BLOB_TTL_SECONDS", "86400")
            ),
            blob_per_party_quota_bytes=int(
                os.getenv(
                    "BIGBOX_RELAY_BLOB_PER_PARTY_QUOTA_BYTES",
                    str(1024 * 1024 * 1024),
                )
            ),
            blob_total_quota_bytes=int(
                os.getenv(
                    "BIGBOX_RELAY_BLOB_TOTAL_QUOTA_BYTES",
                    str(2 * 1024 * 1024 * 1024),
                )
            ),
            blob_min_free_bytes=int(
                os.getenv(
                    "BIGBOX_RELAY_BLOB_MIN_FREE_BYTES",
                    str(64 * 1024 * 1024),
                )
            ),
            blob_cleanup_interval_seconds=int(
                os.getenv("BIGBOX_RELAY_BLOB_CLEANUP_INTERVAL_SECONDS", "60")
            ),
        )


def create_app(config: RelayConfig | None = None) -> FastAPI:
    config = config or RelayConfig.from_environment()
    if not config.phone_token or not config.computer_token:
        raise RuntimeError("Relay phone and computer tokens must be configured")

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        async def cleanup_loop() -> None:
            while True:
                await asyncio.sleep(max(1, config.blob_cleanup_interval_seconds))
                store = application.state.blobs
                if store is not None:
                    await asyncio.to_thread(store.cleanup_expired)

        blob_store_value = application.state.blobs
        if blob_store_value is not None:
            await asyncio.to_thread(blob_store_value.cleanup_expired)
        task = asyncio.create_task(cleanup_loop())
        try:
            yield
        finally:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    app = FastAPI(
        title="Bigbox Relay",
        version="0.8.0",
        docs_url=None,
        redoc_url=None,
        lifespan=lifespan,
    )
    app.state.config = config
    app.state.store = (
        SqliteRelayStore(
            config.database_path,
            retention_seconds=config.retention_seconds,
        )
        if config.database_path
        else RelayStore(retention_seconds=config.retention_seconds)
    )
    app.state.blobs = (
        BlobStore(
            config.blob_root,
            ttl_seconds=config.blob_ttl_seconds,
            per_party_quota_bytes=config.blob_per_party_quota_bytes,
            total_quota_bytes=config.blob_total_quota_bytes,
            min_free_bytes=config.blob_min_free_bytes,
        )
        if config.blob_root
        else None
    )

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
    def health(request: Request) -> dict[str, object]:
        blobs = request.app.state.blobs
        blob_readiness = (
            blobs.readiness()
            if blobs is not None
            else {"status": "disabled"}
        )
        return {
            "status": (
                "ready"
                if blob_readiness["status"] in {"ready", "disabled"}
                else "degraded"
            ),
            "blobs": blob_readiness,
        }

    @app.get("/ready")
    def ready(request: Request) -> dict[str, object]:
        result = health(request)
        if result["status"] != "ready":
            raise HTTPException(status_code=503, detail=result)
        return result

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
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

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

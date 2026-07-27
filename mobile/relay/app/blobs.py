"""Opaque resumable blob storage for encrypted attachments."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from threading import RLock

from .models import BlobInitRequest, BlobStatus, Party


class BlobConflictError(ValueError):
    pass


class BlobNotFoundError(ValueError):
    pass


class BlobStore:
    def __init__(self, root: str | Path) -> None:
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self._lock = RLock()

    def initialize(self, request: BlobInitRequest) -> BlobStatus:
        with self._lock:
            metadata_path = self._metadata_path(request.blob_id)
            if metadata_path.exists():
                metadata = self._load(request.blob_id)
                if metadata["sha256"] != request.sha256 or metadata["size"] != request.size:
                    raise BlobConflictError("Blob ID already has different metadata")
                return self.status(request.blob_id)
            metadata_path.write_text(
                json.dumps(request.model_dump(), ensure_ascii=True),
                encoding="ascii",
            )
            self._part_path(request.blob_id).touch(exist_ok=False)
            return self.status(request.blob_id)

    def append(self, blob_id: str, party: Party, offset: int, chunk: bytes) -> BlobStatus:
        if not chunk or len(chunk) > 1024 * 1024:
            raise ValueError("Blob chunk must be between 1 byte and 1 MiB")
        with self._lock:
            metadata = self._load(blob_id)
            if metadata["sender"] != party:
                raise PermissionError("Only the sender may upload this blob")
            path = self._part_path(blob_id)
            if not path.exists():
                raise BlobConflictError("Blob is already finalized")
            current = path.stat().st_size
            if offset != current:
                raise BlobConflictError(f"Expected offset {current}")
            if current + len(chunk) > metadata["size"]:
                raise ValueError("Chunk exceeds declared blob size")
            with path.open("ab") as stream:
                stream.write(chunk)
            return self.status(blob_id)

    def finalize(self, blob_id: str, party: Party) -> BlobStatus:
        with self._lock:
            metadata = self._load(blob_id)
            if metadata["sender"] != party:
                raise PermissionError("Only the sender may finalize this blob")
            part = self._part_path(blob_id)
            if not part.exists():
                return self.status(blob_id)
            if part.stat().st_size != metadata["size"]:
                raise BlobConflictError("Blob upload is incomplete")
            digest = hashlib.sha256()
            with part.open("rb") as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(chunk)
            if digest.hexdigest() != metadata["sha256"]:
                raise BlobConflictError("Blob checksum mismatch")
            part.replace(self._blob_path(blob_id))
            return self.status(blob_id)

    def status(self, blob_id: str) -> BlobStatus:
        metadata = self._load(blob_id)
        blob = self._blob_path(blob_id)
        part = self._part_path(blob_id)
        path = blob if blob.exists() else part
        if not path.exists():
            raise BlobNotFoundError(blob_id)
        return BlobStatus(
            blob_id=blob_id,
            sender=metadata["sender"],
            recipient=metadata["recipient"],
            size=metadata["size"],
            received=path.stat().st_size,
            complete=blob.exists(),
        )

    def download_path(self, blob_id: str, party: Party) -> Path:
        metadata = self._load(blob_id)
        if metadata["recipient"] != party:
            raise PermissionError("Only the recipient may download this blob")
        path = self._blob_path(blob_id)
        if not path.is_file():
            raise BlobConflictError("Blob is not finalized")
        return path

    def delete(self, blob_id: str, party: Party) -> None:
        metadata = self._load(blob_id)
        if metadata["recipient"] != party:
            raise PermissionError("Only the recipient may delete this blob")
        with self._lock:
            for path in (
                self._blob_path(blob_id),
                self._part_path(blob_id),
                self._metadata_path(blob_id),
            ):
                path.unlink(missing_ok=True)

    def _load(self, blob_id: str) -> dict:
        metadata_path = self._metadata_path(blob_id)
        if not metadata_path.is_file():
            raise BlobNotFoundError(blob_id)
        return json.loads(metadata_path.read_text(encoding="ascii"))

    def _safe_path(self, blob_id: str, suffix: str) -> Path:
        if not blob_id or any(character not in "abcdef0123456789-" for character in blob_id):
            raise BlobNotFoundError(blob_id)
        path = (self.root / f"{blob_id}{suffix}").resolve()
        if path.parent != self.root:
            raise BlobNotFoundError(blob_id)
        return path

    def _metadata_path(self, blob_id: str) -> Path:
        return self._safe_path(blob_id, ".json")

    def _part_path(self, blob_id: str) -> Path:
        return self._safe_path(blob_id, ".part")

    def _blob_path(self, blob_id: str) -> Path:
        return self._safe_path(blob_id, ".blob")

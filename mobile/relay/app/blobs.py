"""Opaque resumable blob storage for encrypted attachments."""

from __future__ import annotations

import hashlib
import json
import shutil
import time
from collections.abc import Callable
from pathlib import Path
from threading import RLock

from .models import BlobInitRequest, BlobStatus, Party


class BlobConflictError(ValueError):
    pass


class BlobNotFoundError(ValueError):
    pass


class BlobStore:
    def __init__(
        self,
        root: str | Path,
        *,
        ttl_seconds: int = 86_400,
        per_party_quota_bytes: int = 1024 * 1024 * 1024,
        total_quota_bytes: int = 2 * 1024 * 1024 * 1024,
        min_free_bytes: int = 64 * 1024 * 1024,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.ttl_seconds = max(1, int(ttl_seconds))
        self.per_party_quota_bytes = max(1, int(per_party_quota_bytes))
        self.total_quota_bytes = max(1, int(total_quota_bytes))
        self.min_free_bytes = max(0, int(min_free_bytes))
        self.clock = clock
        self._lock = RLock()
        self.cleanup_expired()

    def initialize(self, request: BlobInitRequest) -> BlobStatus:
        with self._lock:
            self.cleanup_expired()
            metadata_path = self._metadata_path(request.blob_id)
            if metadata_path.exists():
                metadata = self._load(request.blob_id)
                if metadata["sha256"] != request.sha256 or metadata["size"] != request.size:
                    raise BlobConflictError("Blob ID already has different metadata")
                return self.status(request.blob_id)
            self._ensure_capacity(request.sender, request.size)
            now = self.clock()
            metadata = {
                **request.model_dump(),
                "created_at": now,
                "expires_at": now + self.ttl_seconds,
            }
            metadata_path.write_text(
                json.dumps(metadata, ensure_ascii=True),
                encoding="ascii",
            )
            self._part_path(request.blob_id).touch(exist_ok=False)
            return self.status(request.blob_id)

    def append(self, blob_id: str, party: Party, offset: int, chunk: bytes) -> BlobStatus:
        if not chunk or len(chunk) > 1024 * 1024:
            raise ValueError("Blob chunk must be between 1 byte and 1 MiB")
        with self._lock:
            self.cleanup_expired()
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
            self._ensure_disk_ready(len(chunk))
            with path.open("ab") as stream:
                stream.write(chunk)
            return self.status(blob_id)

    def finalize(self, blob_id: str, party: Party) -> BlobStatus:
        with self._lock:
            self.cleanup_expired()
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
        self.cleanup_expired()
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
        self.cleanup_expired()
        metadata = self._load(blob_id)
        if metadata["recipient"] != party:
            raise PermissionError("Only the recipient may download this blob")
        path = self._blob_path(blob_id)
        if not path.is_file():
            raise BlobConflictError("Blob is not finalized")
        return path

    def delete(self, blob_id: str, party: Party) -> None:
        self.cleanup_expired()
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

    def cleanup_expired(self) -> int:
        """Delete expired metadata and payloads atomically under the store lock."""
        removed = 0
        with self._lock:
            now = self.clock()
            for metadata_path in self.root.glob("*.json"):
                try:
                    metadata = json.loads(metadata_path.read_text(encoding="ascii"))
                except (OSError, json.JSONDecodeError):
                    continue
                expires_at = float(
                    metadata.get(
                        "expires_at",
                        metadata_path.stat().st_mtime + self.ttl_seconds,
                    )
                )
                if expires_at > now:
                    continue
                blob_id = metadata_path.stem
                self._blob_path(blob_id).unlink(missing_ok=True)
                self._part_path(blob_id).unlink(missing_ok=True)
                metadata_path.unlink(missing_ok=True)
                removed += 1
        return removed

    def readiness(self) -> dict[str, object]:
        """Report writable storage, disk headroom, and quota consumption."""
        writable = True
        error = ""
        probe = self.root / ".readiness-probe"
        try:
            probe.write_bytes(b"ready")
            probe.unlink(missing_ok=True)
        except OSError as exc:
            writable = False
            error = type(exc).__name__
        usage = self._reserved_usage()
        free_bytes = shutil.disk_usage(self.root).free
        ready = writable and free_bytes >= self.min_free_bytes
        return {
            "status": "ready" if ready else "degraded",
            "writable": writable,
            "free_bytes": free_bytes,
            "min_free_bytes": self.min_free_bytes,
            "reserved_bytes": usage["total"],
            "total_quota_bytes": self.total_quota_bytes,
            "per_party_reserved_bytes": usage["by_party"],
            "per_party_quota_bytes": self.per_party_quota_bytes,
            "error": error,
        }

    def _ensure_capacity(self, party: Party, requested_bytes: int) -> None:
        usage = self._reserved_usage()
        if usage["total"] + requested_bytes > self.total_quota_bytes:
            raise ValueError("Relay blob total quota exceeded")
        if usage["by_party"].get(party, 0) + requested_bytes > self.per_party_quota_bytes:
            raise ValueError("Relay blob sender quota exceeded")
        self._ensure_disk_ready(requested_bytes)

    def _ensure_disk_ready(self, requested_bytes: int) -> None:
        if shutil.disk_usage(self.root).free - requested_bytes < self.min_free_bytes:
            raise ValueError("Relay blob storage has insufficient free space")

    def _reserved_usage(self) -> dict:
        by_party: dict[str, int] = {}
        total = 0
        for metadata_path in self.root.glob("*.json"):
            try:
                metadata = json.loads(metadata_path.read_text(encoding="ascii"))
                size = int(metadata["size"])
                sender = str(metadata["sender"])
            except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError):
                continue
            total += size
            by_party[sender] = by_party.get(sender, 0) + size
        return {"total": total, "by_party": by_party}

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

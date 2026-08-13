"""Polling connector between the opaque relay and local Bigbox."""

from __future__ import annotations

import json
import logging
import shutil
import threading
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Protocol

from mobile.protocol.envelope import (
    EncryptedEnvelope,
    decrypt_file,
    decrypt_payload,
    encrypt_file,
    encrypt_payload,
)

from .bigbox_adapter import BigboxAdapter, LocalApiError
from .tts import CloudTts

logger = logging.getLogger(__name__)


class RelayClient(Protocol):
    def heartbeat(self) -> None: ...
    def next_message(self) -> dict[str, Any] | None: ...
    def publish(self, envelope: dict[str, Any]) -> None: ...
    def acknowledge(self, message_id: str) -> None: ...
    def initialize_blob(
        self, *, blob_id: str, sender: str, recipient: str, size: int, sha256: str
    ) -> dict[str, Any]: ...
    def upload_blob(self, blob_id: str, path: str | Path, *, offset: int = 0) -> None: ...
    def download_blob(self, blob_id: str, destination: str | Path) -> None: ...
    def delete_blob(self, blob_id: str) -> None: ...


class RelayHttpClient:
    def __init__(self, base_url: str, token: str, *, timeout_seconds: int = 30) -> None:
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.timeout_seconds = timeout_seconds

    def heartbeat(self) -> None:
        self._request("POST", "/v1/presence", {"online": True})

    def next_message(self) -> dict[str, Any] | None:
        value = self._request("GET", "/v1/messages/next")
        return value

    def publish(self, envelope: dict[str, Any]) -> None:
        self._request("POST", "/v1/messages", envelope)

    def acknowledge(self, message_id: str) -> None:
        self._request("POST", "/v1/messages/ack", {"message_id": message_id})

    def initialize_blob(
        self,
        *,
        blob_id: str,
        sender: str,
        recipient: str,
        size: int,
        sha256: str,
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            "/v1/blobs",
            {
                "blob_id": blob_id,
                "sender": sender,
                "recipient": recipient,
                "size": size,
                "sha256": sha256,
            },
        )

    def upload_blob(self, blob_id: str, path: str | Path, *, offset: int = 0) -> None:
        with Path(path).open("rb") as stream:
            stream.seek(offset)
            current = offset
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                self._request_bytes(
                    "PUT",
                    f"/v1/blobs/{blob_id}?offset={current}",
                    chunk,
                )
                current += len(chunk)
        self._request("POST", f"/v1/blobs/{blob_id}/finalize")

    def download_blob(self, blob_id: str, destination: str | Path) -> None:
        request = self._build_request("GET", f"/v1/blobs/{blob_id}/content")
        try:
            with (
                urllib.request.urlopen(
                    request,
                    timeout=self.timeout_seconds,
                ) as response,
                Path(destination).open("wb") as output,
            ):
                shutil.copyfileobj(response, output, length=1024 * 1024)
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f"Relay returned HTTP {exc.code} for blob download") from exc
        except urllib.error.URLError as exc:
            raise RuntimeError("Relay is unavailable") from exc

    def delete_blob(self, blob_id: str) -> None:
        self._request("DELETE", f"/v1/blobs/{blob_id}")

    def _request(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
    ) -> Any:
        data = (
            json.dumps(payload, ensure_ascii=False).encode("utf-8")
            if payload is not None
            else None
        )
        request = self._build_request(
            method,
            path,
            data,
            content_type="application/json; charset=utf-8",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout_seconds) as response:
                if response.status == 204:
                    return None
                return json.load(response)
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f"Relay returned HTTP {exc.code} for {path}") from exc
        except urllib.error.URLError as exc:
            raise RuntimeError("Relay is unavailable") from exc

    def _request_bytes(self, method: str, path: str, data: bytes) -> Any:
        request = self._build_request(
            method,
            path,
            data,
            content_type="application/octet-stream",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout_seconds) as response:
                return json.load(response)
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f"Relay returned HTTP {exc.code} for {path}") from exc
        except urllib.error.URLError as exc:
            raise RuntimeError("Relay is unavailable") from exc

    def _build_request(
        self,
        method: str,
        path: str,
        data: bytes | None = None,
        *,
        content_type: str | None = None,
    ) -> urllib.request.Request:
        headers = {"Authorization": f"Bearer {self.token}"}
        if content_type:
            headers["Content-Type"] = content_type
        return urllib.request.Request(
            f"{self.base_url}{path}",
            data=data,
            headers=headers,
            method=method,
        )


class Connector:
    def __init__(
        self,
        relay: RelayClient,
        bigbox: BigboxAdapter,
        encryption_key: str,
        *,
        download_dir: str | Path = "memory/remote_downloads",
        tts: CloudTts | None = None,
    ) -> None:
        self.relay = relay
        self.bigbox = bigbox
        self.encryption_key = encryption_key
        self.download_dir = Path(download_dir).resolve()
        self.tts = tts

    def process_once(self) -> bool:
        self.relay.heartbeat()
        queued = self.relay.next_message()
        if queued is None:
            return False

        envelope_value = queued.get("envelope")
        if not isinstance(envelope_value, dict):
            raise TypeError("Relay returned an invalid queued envelope")
        envelope = EncryptedEnvelope.from_dict(envelope_value)
        if envelope.sender != "phone" or envelope.recipient != "computer":
            raise RuntimeError("Relay returned a message with invalid routing")

        request_payload = decrypt_payload(self.encryption_key, envelope)
        blob_id: str | None = None
        encrypted_path: Path | None = None
        decrypted_path: Path | None = None
        if request_payload.get("type") in {"blob_attachment", "voice_audio"}:
            original_type = request_payload.get("type")
            blob_id = str(request_payload.get("blob_id", ""))
            nonce = str(request_payload.get("nonce", ""))
            filename = Path(str(request_payload.get("filename", ""))).name
            suffix = Path(filename).suffix.casefold()
            if not blob_id or not nonce or not filename or not suffix:
                raise ValueError("Encrypted blob attachment metadata is incomplete")
            self.download_dir.mkdir(parents=True, exist_ok=True)
            encrypted_path = self.download_dir / f"{blob_id}.blob"
            decrypted_path = self.download_dir / f"{blob_id}{suffix}"
            self.relay.download_blob(blob_id, encrypted_path)
            decrypt_file(
                self.encryption_key,
                encrypted_path,
                decrypted_path,
                nonce,
            )
            request_payload = {
                **request_payload,
                "type": (
                    "local_voice"
                    if original_type == "voice_audio"
                    else "local_attachment"
                ),
                "filename": filename,
                "path": str(decrypted_path),
            }
        try:
            response_payload = self.bigbox.invoke(request_payload)
        except LocalApiError as exc:
            response_payload = {
                "type": "request_error",
                "status": exc.status,
                "code": exc.code,
                "message": exc.message,
            }
        except RuntimeError as exc:
            if request_payload.get("type") == "local_voice":
                text = (
                    "这条语音已安全收到，但当前通义套餐不包含语音识别服务。"
                    "我已跳过它并继续处理后面的消息。"
                )
                task_type = "voice_unavailable"
            else:
                logger.warning(
                    "Remote message %s could not be processed: %s",
                    envelope.message_id,
                    exc,
                )
                text = (
                    "消息已经送达电脑，但 Bigbox 处理超时或暂时不可用。"
                    "这条消息已从队列释放，请稍后重新发送。"
                )
                task_type = "remote_processing_failed"
            response_payload = {
                "type": "text",
                "text": text,
                "agent": "manager_agent",
                "task_type": task_type,
            }
        outgoing_payload = {
            **response_payload,
            "in_reply_to": envelope.message_id,
        }
        if (
            self.tts is not None
            and response_payload.get("type") == "text"
            and isinstance(response_payload.get("text"), str)
        ):
            outgoing_payload = self._attach_spoken_reply(outgoing_payload)
        response = encrypt_payload(
            self.encryption_key,
            outgoing_payload,
            sender="computer",
            recipient="phone",
        )
        self.relay.publish(response.to_dict())
        self.relay.acknowledge(envelope.message_id)
        if blob_id is not None:
            self.relay.delete_blob(blob_id)
            for path in (encrypted_path, decrypted_path):
                if path is not None:
                    path.unlink(missing_ok=True)
        return True

    def _attach_spoken_reply(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Upload an encrypted cloud voice; retain plain text on every failure."""
        try:
            result = self.tts.synthesize(str(payload["text"])) if self.tts else None
            if result is None:
                return payload
            blob_id = uuid.uuid4().hex
            self.download_dir.mkdir(parents=True, exist_ok=True)
            encrypted_path = self.download_dir / f"{blob_id}.tts.blob"
            try:
                metadata = encrypt_file(
                    self.encryption_key,
                    result.path,
                    encrypted_path,
                )
                initialized = self.relay.initialize_blob(
                    blob_id=blob_id,
                    sender="computer",
                    recipient="phone",
                    size=metadata["size"],
                    sha256=metadata["sha256"],
                )
                offset = int(initialized.get("received", 0))
                self.relay.upload_blob(blob_id, encrypted_path, offset=offset)
                return {
                    **payload,
                    "type": "audio_reply",
                    "blob_id": blob_id,
                    "nonce": metadata["nonce"],
                    "filename": f"bigbox-{blob_id}.mp3",
                    "content_type": result.content_type,
                    "encrypted_size": metadata["size"],
                    "tts_provider": result.provider,
                    "tts_model": result.model,
                    "tts_voice": result.voice,
                    "tts_cached": result.cached,
                }
            finally:
                encrypted_path.unlink(missing_ok=True)
        except Exception:
            logger.exception("Cloud voice delivery failed; sending text reply")
            return payload

    def run_forever(
        self,
        *,
        poll_seconds: float = 1.5,
        stop_event: threading.Event | None = None,
        heartbeat_seconds: float = 5.0,
    ) -> None:
        stop_event = stop_event or threading.Event()
        heartbeat_thread = threading.Thread(
            target=self._heartbeat_forever,
            args=(stop_event, heartbeat_seconds),
            name="bigbox-relay-heartbeat",
            daemon=True,
        )
        heartbeat_thread.start()
        delay = poll_seconds
        while not stop_event.is_set():
            try:
                handled = self.process_once()
                delay = poll_seconds if handled else min(max(poll_seconds, delay * 1.25), 10)
            except Exception:
                logger.exception("Bigbox remote connector poll failed")
                delay = min(max(poll_seconds, delay * 2), 30)
            stop_event.wait(delay)
        heartbeat_thread.join(timeout=max(heartbeat_seconds * 2, 1))

    def _heartbeat_forever(
        self,
        stop_event: threading.Event,
        interval_seconds: float,
    ) -> None:
        while not stop_event.is_set():
            try:
                self.relay.heartbeat()
            except RuntimeError:
                pass
            stop_event.wait(interval_seconds)

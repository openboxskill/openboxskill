"""Run an opt-in encrypted blob round trip against the configured live relay."""

from __future__ import annotations

import json
import os
import tempfile
import time
from pathlib import Path
from uuid import uuid4

from mobile.connector.client import RelayHttpClient
from mobile.protocol.envelope import (
    EncryptedEnvelope,
    decrypt_payload,
    encrypt_file,
    encrypt_payload,
)


def main() -> None:
    pairing_path = Path(
        os.getenv("BIGBOX_PHONE_PAIRING", "mobile/private/phone-pairing.json")
    )
    pairing = json.loads(pairing_path.read_text(encoding="utf-8"))
    client = RelayHttpClient(pairing["relay_url"], pairing["phone_token"])
    key = pairing["encryption_key"]
    with tempfile.TemporaryDirectory(prefix="bigbox-live-blob-") as directory:
        root = Path(directory)
        source = root / "phone-large-note.md"
        encrypted = root / "phone-large-note.blob"
        source.write_text(
            "# 手机端大文件链路验证\n\n"
            "请确认收到这个通过云端中继、端到端加密、分块上传的附件。\n"
            + ("Bigbox encrypted attachment test.\n" * 100_000),
            encoding="utf-8",
        )
        metadata = encrypt_file(key, source, encrypted)
        blob_id = str(uuid4())
        status = client.initialize_blob(
            blob_id=blob_id,
            sender="phone",
            recipient="computer",
            size=metadata["size"],
            sha256=metadata["sha256"],
        )
        client.upload_blob(blob_id, encrypted, offset=int(status.get("received", 0)))
        request = encrypt_payload(
            key,
            {
                "type": "blob_attachment",
                "blob_id": blob_id,
                "nonce": metadata["nonce"],
                "filename": source.name,
                "content_type": "text/markdown",
                "text": "简短确认你已收到并能读取这个附件。",
            },
            sender="phone",
            recipient="computer",
        )
        client.publish(request.to_dict())
        deadline = time.monotonic() + 180
        while time.monotonic() < deadline:
            queued = client.next_message()
            if queued is None:
                time.sleep(1)
                continue
            envelope = EncryptedEnvelope.from_dict(queued["envelope"])
            response = decrypt_payload(key, envelope)
            client.acknowledge(envelope.message_id)
            if response.get("in_reply_to") == request.message_id:
                print(
                    json.dumps(
                        {
                            "status": "PASS",
                            "source_bytes": source.stat().st_size,
                            "encrypted_bytes": metadata["size"],
                            "response": response.get("text"),
                        },
                        ensure_ascii=False,
                    )
                )
                return
        raise TimeoutError("Timed out waiting for Bigbox blob response")


if __name__ == "__main__":
    main()

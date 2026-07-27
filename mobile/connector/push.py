"""Push notifications from Bigbox to the paired Android phone.

Usage:
    from mobile.connector.push import push_to_phone

    push_to_phone("AInews 已出刊", "今天 5 条精选")
    push_to_phone("长任务完成", "代码审查已生成报告", data={"task_id": "abc"})

The function is synchronous and returns True on success, False on failure.
It reads credentials from mobile/private/connector.env (same file the connector uses).
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from dotenv import dotenv_values

from mobile.protocol.envelope import encrypt_payload

from .client import RelayHttpClient

logger = logging.getLogger(__name__)

_ENV_PATH = Path(__file__).resolve().parent.parent / "private" / "connector.env"


def _load_config() -> tuple[str, str, str] | None:
    if not _ENV_PATH.is_file():
        return None
    values = dotenv_values(_ENV_PATH)
    relay_url = str(values.get("BIGBOX_RELAY_URL") or "")
    token = str(values.get("BIGBOX_RELAY_COMPUTER_TOKEN") or "")
    key = str(values.get("BIGBOX_REMOTE_ENCRYPTION_KEY") or "")
    if not relay_url or not token or not key:
        return None
    return relay_url, token, key


def push_to_phone(
    title: str,
    body: str,
    *,
    data: dict[str, Any] | None = None,
    msg_type: str = "notification",
) -> bool:
    """Send a push notification to the paired phone via the relay.

    Args:
        title: Notification title (shown in the system notification bar).
        body: Notification body text.
        data: Optional extra key-value pairs attached to the payload.
        msg_type: Message type field; defaults to "notification".

    Returns:
        True if the message was accepted by the relay, False otherwise.
    """
    config = _load_config()
    if config is None:
        logger.warning("push_to_phone: connector.env missing or incomplete")
        return False

    relay_url, token, key = config
    payload: dict[str, Any] = {
        "type": msg_type,
        "title": title,
        "body": body,
    }
    if data:
        payload["data"] = data

    try:
        envelope = encrypt_payload(
            key,
            payload,
            sender="computer",
            recipient="phone",
        )
        client = RelayHttpClient(relay_url, token)
        client.publish(envelope.to_dict())
        logger.info("push_to_phone: sent '%s' to phone", title)
        return True
    except Exception:
        logger.exception("push_to_phone: failed to send '%s'", title)
        return False

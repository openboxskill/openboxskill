"""Lifecycle helpers for attaching the connector to the Bigbox desktop app."""

from __future__ import annotations

import logging
import threading
from pathlib import Path

from dotenv import dotenv_values

from .bigbox_adapter import BigboxAdapter
from .client import Connector, RelayHttpClient
from .tts import CloudTts

logger = logging.getLogger(__name__)


def start_remote_connector(
    bigbox_url: str,
    config_path: str | Path,
    *,
    api_token: str | None = None,
) -> tuple[threading.Thread, threading.Event] | None:
    path = Path(config_path)
    if not path.is_file():
        return None
    values = dotenv_values(path)
    relay_url = str(values.get("BIGBOX_RELAY_URL") or "")
    token = str(values.get("BIGBOX_RELAY_COMPUTER_TOKEN") or "")
    key = str(values.get("BIGBOX_REMOTE_ENCRYPTION_KEY") or "")
    if not relay_url or not token or not key:
        logger.warning("Bigbox Remote connector config is incomplete")
        return None

    connector = Connector(
        RelayHttpClient(relay_url, token),
        BigboxAdapter(bigbox_url, api_token=api_token),
        key,
        tts=CloudTts(),
    )
    stop_event = threading.Event()
    thread = threading.Thread(
        target=connector.run_forever,
        kwargs={"stop_event": stop_event},
        name="bigbox-remote-connector",
        daemon=True,
    )
    thread.start()
    return thread, stop_event

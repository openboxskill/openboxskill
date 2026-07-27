"""Transcribe a locally staged voice message with Qwen ASR."""

from __future__ import annotations

import base64
import json
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

JsonSender = Callable[[urllib.request.Request], Any]


def transcribe_audio(
    path: str | Path,
    *,
    api_key: str,
    base_url: str,
    sender: JsonSender | None = None,
) -> str:
    source = Path(path)
    size = source.stat().st_size
    if size <= 0 or size > 10 * 1024 * 1024:
        raise ValueError("Voice recording must be between 1 byte and 10 MB")
    encoded = base64.b64encode(source.read_bytes()).decode("ascii")
    payload = {
        "model": "qwen3-asr-flash",
        "messages": [
            {
                "role": "user",
                "content": [
                    {
                        "type": "input_audio",
                        "input_audio": {"data": f"data:audio/mp4;base64,{encoded}"},
                    }
                ],
            }
        ],
        "stream": False,
        "asr_options": {"language": "zh", "enable_itn": True},
    }
    request = urllib.request.Request(
        f"{base_url.rstrip('/')}/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    open_request = sender or (lambda value: urllib.request.urlopen(value, timeout=120))
    try:
        with open_request(request) as response:
            result = json.load(response)
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"Qwen ASR returned HTTP {exc.code}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError("Qwen ASR is unavailable") from exc
    try:
        text = result["choices"][0]["message"]["content"].strip()
    except (KeyError, IndexError, AttributeError, TypeError) as exc:
        raise RuntimeError("Qwen ASR returned an invalid response") from exc
    if not text:
        raise RuntimeError("没有识别到语音内容")
    return text

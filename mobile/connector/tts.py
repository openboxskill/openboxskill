"""Cached MiniMax cloud text-to-speech."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class TtsResult:
    path: Path
    provider: str
    model: str
    voice: str
    cached: bool
    content_type: str = "audio/mpeg"


def prepare_spoken_text(text: str, *, maximum: int = 10_000) -> str:
    """Remove noisy Markdown while retaining the full readable answer."""
    value = re.sub(r"```.*?```", " 代码段已省略。 ", text, flags=re.DOTALL)
    value = re.sub(r"`([^`]+)`", r"\1", value)
    value = re.sub(r"https?://\S+", "链接", value)
    value = re.sub(r"(?:[A-Za-z]:\\|/)[^\s，。！？；]+", "文件路径", value)
    value = re.sub(r"(?m)^\s{0,3}#{1,6}\s*", "", value)
    value = re.sub(r"(?m)^\s*\|?[\s:|-]+\|[\s:|-]+\|?\s*$", "", value)
    value = value.replace("|", "，")
    value = re.sub(r"[*_~>]", "", value)
    value = re.sub(r"\s+", " ", value).strip()
    return value[:maximum]


class CloudTts:
    def __init__(
        self,
        cache_dir: str | Path = "memory/tts_cache",
        *,
        eleven_key: str | None = None,
        minimax_key: str | None = None,
        request: Callable[[urllib.request.Request, int], bytes] | None = None,
    ) -> None:
        self.cache_dir = Path(cache_dir).resolve()
        self.eleven_key = eleven_key or os.getenv("ELEVENLABS_API_KEY", "")
        self.minimax_key = minimax_key or os.getenv("MINIMAX_API_KEY", "")
        self._request = request or self._urlopen

    @property
    def enabled(self) -> bool:
        return bool(self.eleven_key or self.minimax_key)

    def synthesize(self, text: str) -> TtsResult | None:
        spoken = prepare_spoken_text(text)
        if not spoken or not self.enabled:
            return None
        providers = (
            (
                "minimax",
                self._minimax,
                "speech-2.8-hd",
                "Chinese (Mandarin)_Young_Man",
            ),
        )
        for provider, generate, model, voice in providers:
            if provider == "elevenlabs" and not self.eleven_key:
                continue
            if provider == "minimax" and not self.minimax_key:
                continue
            cache_key = hashlib.sha256(
                json.dumps(
                    # Invalidate older files that have no audio-output warm-up.
                    # Some Android/Bluetooth routes clip roughly the first second.
                    [provider, model, voice, "preroll-v2", spoken],
                    ensure_ascii=False,
                    separators=(",", ":"),
                ).encode("utf-8")
            ).hexdigest()
            destination = self.cache_dir / f"{cache_key}.mp3"
            if destination.is_file() and destination.stat().st_size:
                return TtsResult(destination, provider, model, voice, True)
            try:
                audio = generate(spoken)
                if not audio:
                    raise RuntimeError("TTS provider returned empty audio")
                self.cache_dir.mkdir(parents=True, exist_ok=True)
                temporary = destination.with_suffix(".tmp")
                temporary.write_bytes(audio)
                temporary.replace(destination)
                return TtsResult(destination, provider, model, voice, False)
            except Exception as exc:  # noqa: BLE001 - provider fallback is intentional
                logger.warning("%s TTS unavailable: %s", provider, exc)
        return None

    def _elevenlabs(self, text: str) -> bytes:
        voice_id = "EXAVITQu4vr4xnSDxMaL"
        payload = {
            "text": text,
            "model_id": "eleven_flash_v2_5",
            "voice_settings": {
                "stability": 0.55,
                "similarity_boost": 0.78,
                "style": 0.25,
                "use_speaker_boost": True,
                "speed": 1.0,
            },
            "apply_text_normalization": "auto",
        }
        request = urllib.request.Request(
            "https://api.elevenlabs.io/v1/text-to-speech/"
            f"{voice_id}?output_format=mp3_44100_128",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={
                "xi-api-key": self.eleven_key,
                "Content-Type": "application/json",
            },
            method="POST",
        )
        return self._request(request, 90)

    def _minimax(self, text: str) -> bytes:
        payload: dict[str, Any] = {
            "model": "speech-2.8-hd",
            "text": f"(breath)<#0.8#>{text}",
            "stream": False,
            "voice_setting": {
                "voice_id": "Chinese (Mandarin)_Young_Man",
                "speed": 1.0,
                "vol": 1.0,
                "pitch": 0,
                "emotion": "neutral",
            },
            "language_boost": "Chinese",
            "audio_setting": {
                "sample_rate": 32_000,
                "bitrate": 128_000,
                "format": "mp3",
                "channel": 1,
            },
            "subtitle_enable": False,
            "output_format": "hex",
            "aigc_watermark": False,
        }
        request = urllib.request.Request(
            "https://api-bj.minimaxi.com/v1/t2a_v2",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {self.minimax_key}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        result = json.loads(self._request(request, 120))
        status = result.get("base_resp", {})
        if status.get("status_code") != 0:
            raise RuntimeError(status.get("status_msg") or "MiniMax TTS failed")
        return bytes.fromhex(result["data"]["audio"])

    @staticmethod
    def _urlopen(request: urllib.request.Request, timeout: int) -> bytes:
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.read()
        except urllib.error.HTTPError as exc:
            # Deliberately exclude response bodies: providers sometimes echo details.
            raise RuntimeError(f"HTTP {exc.code}") from exc
        except urllib.error.URLError as exc:
            raise RuntimeError("network unavailable") from exc

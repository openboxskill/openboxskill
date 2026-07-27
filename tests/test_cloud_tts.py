import json

from mobile.connector.tts import CloudTts, prepare_spoken_text


def test_prepare_spoken_text_removes_markdown_noise():
    assert prepare_spoken_text("## 标题\n**你好** `world` https://example.com") == (
        "标题 你好 world 链接"
    )


def test_minimax_audio_is_cached(tmp_path):
    calls = []

    def request(value, timeout):
        calls.append((value, timeout))
        return json.dumps(
            {
                "base_resp": {"status_code": 0},
                "data": {"audio": b"ID3-first-audio".hex()},
            }
        ).encode()

    tts = CloudTts(
        tmp_path,
        eleven_key="",
        minimax_key="minimax-key",
        request=request,
    )

    first = tts.synthesize("你好，Bigbox")
    second = tts.synthesize("你好，Bigbox")

    assert first is not None and first.path.read_bytes() == b"ID3-first-audio"
    assert first.provider == "minimax"
    assert first.cached is False
    assert second is not None and second.path == first.path
    assert second.cached is True
    assert len(calls) == 1
    assert calls[0][0].get_header("Authorization") == "Bearer minimax-key"


def test_minimax_is_used_without_calling_elevenlabs(tmp_path):
    calls = []

    def request(value, _timeout):
        calls.append(value.full_url)
        payload = json.loads(value.data)
        assert payload["voice_setting"]["voice_id"] == (
            "Chinese (Mandarin)_Young_Man"
        )
        assert payload["voice_setting"]["speed"] == 1.0
        assert payload["voice_setting"]["pitch"] == 0
        assert payload["voice_setting"]["emotion"] == "neutral"
        assert payload["text"].startswith("(breath)<#0.8#>")
        return json.dumps(
            {
                "base_resp": {"status_code": 0},
                "data": {"audio": b"minimax-audio".hex()},
            }
        ).encode()

    result = CloudTts(
        tmp_path,
        eleven_key="eleven-key",
        minimax_key="minimax-key",
        request=request,
    ).synthesize("请完整播报")

    assert result is not None
    assert result.provider == "minimax"
    assert result.path.read_bytes() == b"minimax-audio"
    assert calls == ["https://api-bj.minimaxi.com/v1/t2a_v2"]


def test_text_delivery_can_continue_when_minimax_fails(tmp_path):
    def request(_value, _timeout):
        raise RuntimeError("unavailable")

    assert (
        CloudTts(
            tmp_path,
            eleven_key="eleven-key",
            minimax_key="minimax-key",
            request=request,
        ).synthesize("仍然需要返回文字")
        is None
    )

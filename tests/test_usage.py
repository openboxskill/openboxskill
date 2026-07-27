from usage.manager import UsageManager, extract_token_usage


def test_usage_manager_aggregates_without_storing_content(tmp_path):
    path = tmp_path / "usage.jsonl"
    usage = UsageManager(path)

    usage.record(
        "qwen",
        "model",
        success=True,
        duration_ms=120,
        input_tokens=10,
        output_tokens=5,
    )
    usage.record("qwen", "model", success=False, duration_ms=30)

    summary = usage.summary()
    assert summary["total_calls"] == 2
    assert summary["providers"]["qwen"] == {
        "calls": 2,
        "successes": 1,
        "failures": 1,
        "duration_ms": 150,
        "input_tokens": 10,
        "output_tokens": 5,
        "cached_tokens": 0,
    }
    assert "prompt" not in path.read_text(encoding="utf-8")


def test_extract_token_usage_handles_cursor_and_cli_shapes():
    assert extract_token_usage(
        {
            "totalUsage": {
                "inputTokens": 10,
                "outputTokens": 5,
                "cacheReadTokens": 20,
            },
            "runs": [{"usage": {"inputTokens": 10}}],
        }
    ) == {"input_tokens": 10, "output_tokens": 5, "cached_tokens": 20}
    assert extract_token_usage(
        {"usage": {"input_tokens": 7, "output_tokens": 3}}
    ) == {"input_tokens": 7, "output_tokens": 3, "cached_tokens": 0}

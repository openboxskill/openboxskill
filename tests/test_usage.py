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
    assert summary["kinds"]["model"] == summary["providers"]["qwen"]
    assert "prompt" not in path.read_text(encoding="utf-8")


def test_usage_summary_groups_v05_decision_kinds(tmp_path):
    usage = UsageManager(tmp_path / "usage.jsonl")
    for index, kind in enumerate(
        ("router_decision", "planner_decision", "verifier_decision", "synthesizer")
    ):
        usage.record(
            "qwen" if kind != "synthesizer" else "local",
            kind,
            success=index != 2,
            duration_ms=index + 1,
            input_tokens=10,
            output_tokens=2,
        )

    summary = usage.summary()

    assert set(summary["kinds"]) == {
        "router_decision",
        "planner_decision",
        "verifier_decision",
        "synthesizer",
    }
    assert summary["kinds"]["verifier_decision"]["failures"] == 1
    assert summary["kinds"]["planner_decision"]["input_tokens"] == 10
    assert summary["total_calls"] == 4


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
    assert extract_token_usage({"usage": {"input_tokens": 7, "output_tokens": 3}}) == {
        "input_tokens": 7,
        "output_tokens": 3,
        "cached_tokens": 0,
    }


def test_usage_ledger_keeps_privacy_safe_model_route_evidence(tmp_path):
    path = tmp_path / "usage.jsonl"
    UsageManager(path).record(
        "qwen",
        "model",
        success=True,
        duration_ms=10,
        model="qwen3.8-max",
        model_tier="primary",
        route_reason="active_goal_quality_guard",
        run_id="run-1",
    )

    line = path.read_text(encoding="utf-8")
    assert '"model": "qwen3.8-max"' in line
    assert '"model_tier": "primary"' in line
    assert '"route_reason": "active_goal_quality_guard"' in line
    assert '"run_id": "run-1"' in line

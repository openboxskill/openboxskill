"""Verify one-shot structured decisions and their deterministic fallback."""

from __future__ import annotations

import ast
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

from pydantic import BaseModel, Field

from config.settings import Settings
from core.structured import ainvoke_structured, create_decision_model
from usage.manager import UsageManager


class Decision(BaseModel):
    label: str
    confidence: float = Field(ge=0, le=1)


class FakeRunnable:
    def __init__(self, result=None, error: Exception | None = None, delay: float = 0) -> None:
        self.result = result
        self.error = error
        self.delay = delay
        self.calls = 0
        self.messages = None

    async def ainvoke(self, messages):
        self.calls += 1
        self.messages = messages
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.error:
            raise self.error
        return self.result


class FakeModel:
    def __init__(self, runnable: FakeRunnable) -> None:
        self.runnable = runnable
        self.schemas = []

    def with_structured_output(self, schema, *, include_raw=False, **kwargs):
        self.schemas.append((schema, include_raw, kwargs))
        return self.runnable


def _usage_events(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_structured_success_records_tokens_without_prompts(tmp_path):
    path = tmp_path / "usage.jsonl"
    raw = SimpleNamespace(
        usage_metadata={
            "input_tokens": 12,
            "output_tokens": 4,
            "cached_input_tokens": 3,
        }
    )
    runnable = FakeRunnable(
        {
            "raw": raw,
            "parsed": Decision(label="research", confidence=0.9),
            "parsing_error": None,
        }
    )
    model = FakeModel(runnable)

    result = asyncio.run(
        ainvoke_structured(
            model,
            Decision,
            system="private system context",
            user="private user context",
            usage=UsageManager(path),
            usage_provider="qwen",
            usage_kind="router_decision",
        )
    )

    assert result == Decision(label="research", confidence=0.9)
    assert model.schemas == [(Decision, True, {"method": "function_calling"})]
    assert runnable.calls == 1
    event = _usage_events(path)[0]
    assert event["success"] is True
    assert (event["input_tokens"], event["output_tokens"], event["cached_tokens"]) == (12, 4, 3)
    assert "private" not in path.read_text(encoding="utf-8")


def test_structured_validation_failure_returns_none_and_records_failure(tmp_path):
    path = tmp_path / "usage.jsonl"
    raw = SimpleNamespace(usage_metadata={"input_tokens": 2, "output_tokens": 1})
    model = FakeModel(
        FakeRunnable(
            {
                "raw": raw,
                "parsed": {"label": "coding", "confidence": 9},
                "parsing_error": None,
            }
        )
    )

    result = asyncio.run(
        ainvoke_structured(
            model,
            Decision,
            system="system",
            user="user",
            usage=UsageManager(path),
            usage_provider="openai",
            usage_kind="planner_decision",
        )
    )

    assert result is None
    assert model.runnable.calls == 1
    event = _usage_events(path)[0]
    assert event["success"] is False
    assert event["input_tokens"] == 2


def test_structured_provider_exception_returns_none_and_records_failure(tmp_path):
    path = tmp_path / "usage.jsonl"
    model = FakeModel(FakeRunnable(error=RuntimeError("secret provider error")))

    result = asyncio.run(
        ainvoke_structured(
            model,
            Decision,
            system="system",
            user="user",
            usage=UsageManager(path),
            usage_provider="qwen",
            usage_kind="router_decision",
        )
    )

    assert result is None
    assert model.runnable.calls == 1
    assert _usage_events(path)[0]["success"] is False


def test_structured_parsing_error_returns_none_without_retry(tmp_path):
    path = tmp_path / "usage.jsonl"
    model = FakeModel(
        FakeRunnable(
            {
                "raw": SimpleNamespace(usage_metadata={"input_tokens": 3, "output_tokens": 2}),
                "parsed": None,
                "parsing_error": ValueError("invalid json"),
            }
        )
    )

    result = asyncio.run(
        ainvoke_structured(
            model,
            Decision,
            system="system",
            user="user",
            usage=UsageManager(path),
            usage_provider="qwen",
            usage_kind="router_decision",
        )
    )

    assert result is None
    assert model.runnable.calls == 1
    assert _usage_events(path)[0]["success"] is False


def test_structured_timeout_calls_provider_once_and_records_failure(tmp_path):
    path = tmp_path / "usage.jsonl"
    model = FakeModel(FakeRunnable(delay=0.1))

    result = asyncio.run(
        ainvoke_structured(
            model,
            Decision,
            system="system",
            user="user",
            usage=UsageManager(path),
            usage_provider="qwen",
            usage_kind="router_decision",
            timeout_seconds=0.01,
        )
    )

    assert result is None
    assert model.runnable.calls == 1
    assert _usage_events(path)[0]["success"] is False


def test_qwen_decision_model_disables_thinking(monkeypatch):
    captured = {}

    def fake_chat_openai(**kwargs):
        captured.update(kwargs)
        return SimpleNamespace()

    monkeypatch.setattr("core.structured.ChatOpenAI", fake_chat_openai)
    model = create_decision_model(
        Settings(
            _env_file=None,
            llm_provider="qwen",
            qwen_api_key="test-key",
        )
    )

    assert model is not None
    assert captured["model"] == "qwen3.6-flash"
    assert captured["extra_body"] == {"enable_thinking": False}


def test_structured_records_outcome_and_extra_fields(tmp_path):
    path = tmp_path / "usage.jsonl"
    runnable = FakeRunnable(
        {
            "raw": SimpleNamespace(usage_metadata={"input_tokens": 5, "output_tokens": 2}),
            "parsed": Decision(label="retry", confidence=0.8),
            "parsing_error": None,
        }
    )
    model = FakeModel(runnable)
    model.model_name = "qwen3.6-flash"

    result = asyncio.run(
        ainvoke_structured(
            model,
            Decision,
            system="system",
            user="user",
            usage=UsageManager(path),
            usage_provider="qwen",
            usage_kind="verifier_decision",
            usage_outcome=lambda parsed: parsed.label if parsed is not None else None,
            usage_extra={"model_tier": "fast", "task_type": "verification"},
        )
    )

    assert result is not None
    event = _usage_events(path)[0]
    assert event["outcome"] == "retry"
    assert event["model"] == "qwen3.6-flash"
    assert event["model_tier"] == "fast"
    assert event["task_type"] == "verification"


def test_structured_failure_records_no_outcome(tmp_path):
    path = tmp_path / "usage.jsonl"
    model = FakeModel(FakeRunnable(error=RuntimeError("boom")))

    result = asyncio.run(
        ainvoke_structured(
            model,
            Decision,
            system="system",
            user="user",
            usage=UsageManager(path),
            usage_provider="qwen",
            usage_kind="verifier_decision",
            usage_outcome=lambda parsed: parsed.label if parsed is not None else None,
        )
    )

    assert result is None
    event = _usage_events(path)[0]
    assert event["success"] is False
    assert "outcome" not in event


def test_structured_module_parses_as_python_311():
    source = (Path(__file__).parents[1] / "core" / "structured.py").read_text(encoding="utf-8")
    ast.parse(source, feature_version=(3, 11))

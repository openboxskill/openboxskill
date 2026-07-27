"""Concurrency and failure semantics for derived session summaries."""

from __future__ import annotations

import asyncio

from langchain_core.messages import AIMessage

from context.session_store import SessionStore
from context.summarizer import SessionSummarizer
from usage.manager import UsageManager


def _messages(count=8):
    return [
        {
            "id": f"message-{index}",
            "role": "user" if index % 2 == 0 else "assistant",
            "content": f"content {index}",
        }
        for index in range(count)
    ]


def test_same_thread_summarizers_do_not_overwrite_each_other(tmp_path):
    class Model:
        def __init__(self):
            self.calls = 0

        async def ainvoke(self, _messages):
            self.calls += 1
            await asyncio.sleep(0.01)
            return AIMessage(content="rolling summary")

    sessions = SessionStore(tmp_path / "sessions")
    sessions.save("thread", _messages(), {})
    model = Model()
    summarizer = SessionSummarizer(
        sessions,
        model,
        "qwen",
        UsageManager(tmp_path / "usage.jsonl"),
        min_messages=4,
        keep_recent=2,
    )

    async def exercise():
        return await asyncio.gather(
            summarizer.update("thread"),
            summarizer.update("thread"),
        )

    results = asyncio.run(exercise())

    saved = sessions.load("thread")["summary"]
    assert results == [True, False]
    assert model.calls == 1
    assert saved["revision"] == 1
    assert saved["covers_message_ids"] == [
        f"message-{index}" for index in range(6)
    ]


def test_stale_summary_cannot_overwrite_newer_revision(tmp_path):
    sessions = SessionStore(tmp_path / "sessions")
    sessions.save("thread", _messages(), {})

    class Model:
        async def ainvoke(self, _messages):
            assert sessions.compare_and_swap_summary(
                "thread",
                0,
                {
                    "text": "newer",
                    "covers_message_ids": [],
                    "updated_at": "now",
                    "revision": 1,
                },
            )
            return AIMessage(content="stale")

    summarizer = SessionSummarizer(
        sessions,
        Model(),
        "qwen",
        UsageManager(tmp_path / "usage.jsonl"),
        min_messages=4,
        keep_recent=2,
    )

    assert asyncio.run(summarizer.update("thread")) is False
    assert sessions.load("thread")["summary"]["text"] == "newer"


def test_local_mode_never_calls_summary_model(tmp_path):
    sessions = SessionStore(tmp_path / "sessions")
    sessions.save("thread", _messages(), {})
    summarizer = SessionSummarizer(
        sessions,
        None,
        "local",
        UsageManager(tmp_path / "usage.jsonl"),
        min_messages=4,
        keep_recent=2,
    )

    assert asyncio.run(summarizer.update("thread")) is False
    assert sessions.load("thread")["summary"] == {}
    assert not (tmp_path / "usage.jsonl").exists()


def test_summary_failure_does_not_change_session(tmp_path):
    class Model:
        async def ainvoke(self, _messages):
            raise RuntimeError("provider unavailable")

    sessions = SessionStore(tmp_path / "sessions")
    sessions.save("thread", _messages(), {})
    usage_path = tmp_path / "usage.jsonl"
    summarizer = SessionSummarizer(
        sessions,
        Model(),
        "qwen",
        UsageManager(usage_path),
        min_messages=4,
        keep_recent=2,
    )

    assert asyncio.run(summarizer.update("thread")) is False
    assert sessions.load("thread")["summary"] == {}
    assert '"success": false' in usage_path.read_text(encoding="utf-8")

from concurrent.futures import ThreadPoolExecutor

from context.session_store import SessionStore


def test_session_store_round_trip_and_merge(tmp_path):
    store = SessionStore(tmp_path / "sessions")
    store.save(
        "thread-1",
        [{"id": "one", "role": "user", "content": "hello"}],
        {"agent": "knowledge_agent"},
    )

    merged = store.merge_messages(
        "thread-1",
        [
            {"id": "one", "role": "user", "content": "hello"},
            {"id": "two", "role": "assistant", "content": "hi"},
        ],
    )

    assert [message["id"] for message in merged] == ["one", "two"]
    assert store.load("thread-1")["state"]["agent"] == "knowledge_agent"


def test_session_store_hashes_unsafe_thread_ids(tmp_path):
    store = SessionStore(tmp_path / "sessions")

    store.save("../../outside", [], {})

    assert not (tmp_path / "outside.json").exists()
    assert len(list((tmp_path / "sessions").glob("*.json"))) == 1


def test_merge_and_save_is_atomic_for_concurrent_turns(tmp_path):
    store = SessionStore(tmp_path / "sessions")

    def write_turn(index):
        store.merge_and_save(
            "shared-thread",
            [
                {
                    "id": f"user-{index}",
                    "role": "user",
                    "content": str(index),
                }
            ],
            {"last": index},
            append={
                "id": f"assistant-{index}",
                "role": "assistant",
                "content": str(index),
            },
        )

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(write_turn, range(20)))

    messages = store.load("shared-thread")["messages"]
    assert {item["id"] for item in messages} == {
        *(f"user-{index}" for index in range(20)),
        *(f"assistant-{index}" for index in range(20)),
    }


def test_summary_compare_and_swap_preserves_messages_and_revision(tmp_path):
    store = SessionStore(tmp_path / "sessions")
    store.save(
        "summary-thread",
        [{"id": "one", "role": "user", "content": "hello"}],
        {"goal": "test"},
    )
    summary = {
        "text": "summary",
        "covers_message_ids": ["one"],
        "updated_at": "now",
        "revision": 1,
    }

    assert store.compare_and_swap_summary("summary-thread", 0, summary) is True
    assert store.compare_and_swap_summary("summary-thread", 0, summary) is False
    store.merge_and_save(
        "summary-thread",
        [{"id": "two", "role": "assistant", "content": "hi"}],
        {"goal": "updated"},
    )
    saved = store.load("summary-thread")
    assert saved["summary"]["revision"] == 1
    assert [item["id"] for item in saved["messages"]] == ["one", "two"]


def test_delete_removes_messages_and_summary_without_late_recreation(tmp_path):
    store = SessionStore(tmp_path / "sessions")
    store.save("delete-thread", [], {})
    assert store.compare_and_swap_summary(
        "delete-thread",
        0,
        {"text": "summary", "covers_message_ids": [], "revision": 1},
    )

    assert store.delete("delete-thread") is True
    assert store.delete("delete-thread") is False
    assert (
        store.compare_and_swap_summary(
            "delete-thread",
            0,
            {"text": "late", "covers_message_ids": [], "revision": 1},
        )
        is False
    )
    assert store.load("delete-thread")["summary"] == {}

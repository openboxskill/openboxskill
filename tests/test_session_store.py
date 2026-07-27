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

"""Session list summaries stay fast, derived, and rebuildable."""

from __future__ import annotations

import json
import sqlite3

from context.session_store import SessionStore


def test_summary_index_tracks_writes_without_copying_full_conversation(tmp_path):
    store = SessionStore(tmp_path / "sessions")
    sensitive_assistant = "assistant-private-" + ("x" * 2_000)
    long_user = "latest-user-" + ("y" * 2_000)

    store.save(
        "indexed-task",
        [
            {"id": "one", "role": "assistant", "content": sensitive_assistant},
            {"id": "two", "role": "user", "content": long_user},
        ],
        {
            "agent": "work_agent",
            "task_type": "coding",
            "project_context": {"project_name": "Bigbox"},
            "large_runtime_value": "must-not-be-indexed",
        },
    )

    summaries = store.list_session_summaries()
    index_bytes = store._summary_index.path.read_bytes()

    assert summaries[0]["thread_id"] == "indexed-task"
    assert summaries[0]["message_count"] == 2
    assert len(summaries[0]["latest_user"]) == 500
    assert summaries[0]["state"] == {
        "agent": "work_agent",
        "task_type": "coding",
        "project_context": {"project_name": "Bigbox"},
    }
    assert sensitive_assistant.encode() not in index_bytes
    assert b"must-not-be-indexed" not in index_bytes


def test_summary_index_reconciles_changed_and_removed_authoritative_json(tmp_path):
    root = tmp_path / "sessions"
    store = SessionStore(root)
    store.save("changed-task", [{"role": "user", "content": "before"}], {})
    store.save("removed-task", [{"role": "user", "content": "remove"}], {})

    changed_path = store._path("changed-task")
    changed = json.loads(changed_path.read_text(encoding="utf-8"))
    changed["messages"][0]["content"] = "after external change"
    changed_path.write_text(json.dumps(changed), encoding="utf-8")
    store._path("removed-task").unlink()

    reloaded = SessionStore(root)
    summaries = reloaded.list_session_summaries()

    assert [(item["thread_id"], item["latest_user"]) for item in summaries] == [
        ("changed-task", "after external change")
    ]


def test_corrupt_summary_index_rebuilds_from_authoritative_json(tmp_path):
    root = tmp_path / "sessions"
    store = SessionStore(root)
    store.save("durable-task", [{"role": "user", "content": "still here"}], {})
    store._summary_index.path.write_bytes(b"not a sqlite database")

    rebuilt = SessionStore(root)

    assert rebuilt.list_session_summaries()[0]["thread_id"] == "durable-task"
    assert rebuilt.load("durable-task")["messages"][0]["content"] == "still here"


def test_summary_reads_do_not_load_full_session_documents(monkeypatch, tmp_path):
    store = SessionStore(tmp_path / "sessions")
    for index in range(3):
        store.save(
            f"task-{index}",
            [{"role": "user", "content": f"task {index}"}],
            {},
        )
    monkeypatch.setattr(
        store,
        "_load_unlocked",
        lambda _thread_id: (_ for _ in ()).throw(AssertionError("full JSON load")),
    )

    assert len(store.list_session_summaries()) == 3


def test_index_write_failure_does_not_fail_authoritative_session_save(
    monkeypatch,
    tmp_path,
):
    store = SessionStore(tmp_path / "sessions")
    assert store._summary_index is not None
    monkeypatch.setattr(
        store._summary_index,
        "upsert",
        lambda *_args: (_ for _ in ()).throw(sqlite3.DatabaseError("derived failure")),
    )

    saved = store.save(
        "survives-index-failure",
        [{"role": "user", "content": "authoritative"}],
        {},
    )

    assert saved["thread_id"] == "survives-index-failure"
    assert store.load("survives-index-failure")["messages"][0]["content"] == "authoritative"
    assert store.list_session_summaries()[0]["thread_id"] == "survives-index-failure"


def test_reconcile_backfills_search_text_for_existing_index_rows(tmp_path):
    root = tmp_path / "sessions"
    store = SessionStore(root)
    store.save(
        "search-backfill",
        [{"role": "user", "content": "needle task"}],
        {},
    )
    assert store._summary_index is not None
    with store._summary_index._connection() as connection:
        connection.execute(
            "UPDATE session_summaries SET search_text = '' WHERE thread_id = ?",
            ("search-backfill",),
        )

    reloaded = SessionStore(root)

    assert reloaded.list_session_summaries(query="needle")[0]["thread_id"] == "search-backfill"


def test_sidebar_order_rebuilds_from_authoritative_session_json(tmp_path):
    root = tmp_path / "sessions"
    store = SessionStore(root)
    for thread_id in ("one", "two", "three"):
        store.save(thread_id, [], {})
    store.reorder_sidebar("one", before_thread_id="three")
    store._summary_index.path.unlink()

    rebuilt = SessionStore(root)

    assert [item["thread_id"] for item in rebuilt.list_session_summaries()] == [
        "one",
        "three",
        "two",
    ]


def test_legacy_summary_index_migrates_sidebar_order_column(tmp_path):
    root = tmp_path / "sessions"
    root.mkdir()
    database = root / ".session-index.sqlite3"
    with sqlite3.connect(database) as connection:
        connection.execute(
            """CREATE TABLE session_summaries (
                thread_id TEXT PRIMARY KEY,
                source_filename TEXT NOT NULL UNIQUE,
                source_mtime_ns INTEGER NOT NULL,
                source_size INTEGER NOT NULL,
                updated_at TEXT,
                pinned INTEGER NOT NULL,
                archived INTEGER NOT NULL,
                deleted INTEGER NOT NULL,
                search_text TEXT NOT NULL DEFAULT '',
                projection_json TEXT NOT NULL
            )"""
        )

    store = SessionStore(root)

    with store._summary_index._connection() as connection:
        columns = {
            str(row[1])
            for row in connection.execute("PRAGMA table_info(session_summaries)")
        }
    assert "sidebar_order" in columns

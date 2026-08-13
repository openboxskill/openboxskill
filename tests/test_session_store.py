import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from context.session_store import SessionProjectMoveConflict, SessionStore


def test_legacy_session_gets_default_metadata_and_save_preserves_it(tmp_path):
    store = SessionStore(tmp_path / "sessions")
    legacy = {
        "thread_id": "legacy-thread",
        "messages": [{"id": "one", "role": "user", "content": "hello"}],
        "state": {},
        "summary": {},
        "updated_at": "2026-08-01T00:00:00+00:00",
    }
    (store.root / "legacy-thread.json").write_text(
        json.dumps(legacy),
        encoding="utf-8",
    )

    loaded = store.load("legacy-thread")

    assert loaded["metadata"] == {
        "title": None,
        "pinned": False,
        "archived": False,
        "created_at": "2026-08-01T00:00:00+00:00",
        "archived_at": None,
        "parent_thread_id": None,
        "forked_at": None,
        "collaboration_mode": "build",
        "collaboration_mode_source": "system",
        "collaboration_mode_project_path": None,
        "task_permissions": {
            "roots": [],
            "denied_paths": [],
            "read_only_paths": [],
            "allowed_commands": [],
            "denied_commands": [],
            "rules_status": "current",
            "revision": loaded["metadata"]["task_permissions"]["revision"],
        },
            "task_permissions_updated_at": None,
            "handoff_transfer_id": None,
            "handoff_source_host_id": None,
            "handoff_source_thread_id": None,
            "handoff_source_revision": None,
            "handoff_source_mode": None,
            "handoff_imported_at": None,
            "goal_handoff_transfer_id": None,
            "goal_handoff_status": None,
            "goal_handoff_updated_at": None,
            "sidebar_order": None,
            "project_move_id": None,
            "project_move_source_project_id": None,
            "project_move_target_project_id": None,
            "project_moved_at": None,
            "deleted": False,
        "deleted_at": None,
    }
    store.update_metadata("legacy-thread", title="Important task", pinned=True)
    store.save("legacy-thread", loaded["messages"], {"agent": "work_agent"})
    assert store.load("legacy-thread")["metadata"]["title"] == "Important task"
    assert store.load("legacy-thread")["metadata"]["pinned"] is True


def test_project_move_is_atomic_retry_safe_and_resets_project_bound_state(tmp_path):
    store = SessionStore(tmp_path / "sessions")
    source = {
        "project_id": "project_" + "1" * 32,
        "project_path": str(tmp_path / "source"),
        "relative_path": "nested",
        "selected_files": ["secret.py"],
        "worktree_id": "worktree_old",
    }
    target = {
        "project_id": "project_" + "2" * 32,
        "project_path": str(tmp_path / "target"),
        "relative_path": ".",
        "selected_files": [],
    }
    saved = store.save(
        "move-thread",
        [{"id": "one", "role": "user", "content": "keep me"}],
        {"task_type": "code", "agent": "work_agent", "project_context": source},
    )
    store.update_metadata("move-thread", title="Keep title", pinned=True)
    saved = store.set_task_permissions(
        "move-thread",
        {
            "roots": [str(tmp_path)],
            "denied_paths": [],
            "read_only_paths": [],
            "allowed_commands": [["git"]],
            "denied_commands": [],
        },
    )
    move_id = "project_move_" + "a" * 32

    moved, changed = store.move_project(
        "move-thread",
        move_id=move_id,
        expected_updated_at=saved["updated_at"],
        project_context=target,
    )

    assert changed is True
    assert moved["messages"][0]["content"] == "keep me"
    assert moved["metadata"]["title"] == "Keep title"
    assert moved["metadata"]["pinned"] is True
    assert moved["metadata"]["collaboration_mode"] == "plan"
    assert moved["metadata"]["collaboration_mode_source"] == "user"
    assert moved["metadata"]["task_permissions"]["roots"] == []
    assert moved["metadata"]["sidebar_order"] is None
    assert moved["metadata"]["project_move_id"] == move_id
    assert moved["metadata"]["project_move_source_project_id"] == source["project_id"]
    assert moved["metadata"]["project_move_target_project_id"] == target["project_id"]
    assert str(tmp_path) not in str({
        key: value
        for key, value in moved["metadata"].items()
        if key.startswith("project_move_") or key == "project_moved_at"
    })
    assert moved["state"] == {
        "task_type": "pending",
        "agent": None,
        "project_context": target,
        "collaboration_mode": "plan",
    }

    retried, retry_changed = store.move_project(
        "move-thread",
        move_id=move_id,
        expected_updated_at=saved["updated_at"],
        project_context=target,
    )
    assert retry_changed is False
    assert retried["updated_at"] == moved["updated_at"]
    with pytest.raises(SessionProjectMoveConflict, match="changed after"):
        store.move_project(
            "move-thread",
            move_id="project_move_" + "b" * 32,
            expected_updated_at=saved["updated_at"],
            project_context=source,
        )


def test_update_metadata_validates_title_and_archive_timestamp(tmp_path):
    store = SessionStore(tmp_path / "sessions")
    store.save("managed-thread", [], {})

    archived = store.update_metadata("managed-thread", archived=True)

    assert archived is not None
    assert archived["metadata"]["archived"] is True
    assert archived["metadata"]["archived_at"]
    restored = store.update_metadata("managed-thread", archived=False, title=None)
    assert restored["metadata"]["archived_at"] is None
    assert store.update_metadata("missing-thread", pinned=True) is None

    for invalid in ("   ", "x" * 121):
        try:
            store.update_metadata("managed-thread", title=invalid)
        except ValueError:
            pass
        else:
            raise AssertionError("invalid title should be rejected")


def test_sidebar_reorder_is_durable_lane_scoped_and_preserves_activity(tmp_path):
    store = SessionStore(tmp_path / "sessions")
    project = {"project_context": {"project_id": "project_one"}}
    for thread_id in ("task-a", "task-b", "task-c"):
        store.save(
            thread_id,
            [{"role": "user", "content": thread_id}],
            project,
        )
    original_updated_at = store.load("task-a")["updated_at"]

    moved = store.reorder_sidebar("task-a", before_thread_id="task-c")

    assert moved["updated_at"] == original_updated_at
    assert moved["messages"] == [{"role": "user", "content": "task-a"}]
    assert [
        item["thread_id"] for item in store.list_session_summaries()
    ] == ["task-a", "task-c", "task-b"]
    reloaded = SessionStore(store.root)
    assert [
        item["thread_id"] for item in reloaded.list_session_summaries()
    ] == ["task-a", "task-c", "task-b"]
    assert not reloaded._sidebar_reorder_journal_path.exists()

    store.save(
        "other-project",
        [{"role": "user", "content": "other"}],
        {"project_context": {"project_id": "project_two"}},
    )
    try:
        store.reorder_sidebar("task-a", before_thread_id="other-project")
    except ValueError as exc:
        assert "same sidebar lane" in str(exc)
    else:
        raise AssertionError("cross-lane reorder should be rejected")


def test_sidebar_order_resets_when_task_changes_pin_or_archive_lane(tmp_path):
    store = SessionStore(tmp_path / "sessions")
    for thread_id in ("first", "second"):
        store.save(thread_id, [], {})
    store.reorder_sidebar("first", before_thread_id="second")
    assert store.load("first")["metadata"]["sidebar_order"] == 0

    pinned = store.update_metadata("first", pinned=True)
    assert pinned["metadata"]["sidebar_order"] is None
    archived = store.update_metadata("first", archived=True)
    assert archived["metadata"]["sidebar_order"] is None


def test_sidebar_order_resets_when_session_moves_to_another_project(tmp_path):
    store = SessionStore(tmp_path / "sessions")
    for thread_id in ("first", "second"):
        store.save(
            thread_id,
            [],
            {"project_context": {"project_id": "project_before"}},
        )
    store.reorder_sidebar("first", before_thread_id="second")

    moved = store.save(
        "first",
        [],
        {"project_context": {"project_id": "project_after"}},
    )

    assert moved["metadata"]["sidebar_order"] is None


def test_sidebar_reorder_journal_replays_partial_multi_file_update(tmp_path):
    root = tmp_path / "sessions"
    store = SessionStore(root)
    for thread_id in ("first", "second", "third"):
        store.save(thread_id, [], {})
    updates = [
        {"thread_id": "first", "sidebar_order": 2},
        {"thread_id": "second", "sidebar_order": 0},
        {"thread_id": "third", "sidebar_order": 1},
    ]
    store._write_sidebar_reorder_journal_unlocked(updates)
    store._apply_sidebar_reorder_updates_unlocked(updates[:1])

    recovered = SessionStore(root)

    assert [
        item["thread_id"] for item in recovered.list_session_summaries()
    ] == ["second", "third", "first"]
    assert not recovered._sidebar_reorder_journal_path.exists()


def test_sidebar_reorder_keeps_valid_journal_when_apply_is_interrupted(
    monkeypatch,
    tmp_path,
):
    root = tmp_path / "sessions"
    store = SessionStore(root)
    for thread_id in ("first", "second"):
        store.save(thread_id, [], {})
    monkeypatch.setattr(
        store,
        "_apply_sidebar_reorder_updates_unlocked",
        lambda _updates: (_ for _ in ()).throw(OSError("interrupted")),
    )

    try:
        store.reorder_sidebar("first", before_thread_id="second")
    except OSError:
        pass
    else:
        raise AssertionError("interrupted reorder should surface its failure")

    assert store._sidebar_reorder_journal_path.is_file()
    recovered = SessionStore(root)
    assert recovered.load("first")["metadata"]["sidebar_order"] == 0
    assert not recovered._sidebar_reorder_journal_path.exists()


def test_concurrent_sidebar_moves_serialize_without_losing_lane_members(tmp_path):
    store = SessionStore(tmp_path / "sessions")
    for thread_id in ("a", "b", "c", "d"):
        store.save(thread_id, [], {})

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [
            pool.submit(store.reorder_sidebar, "a", before_thread_id="d"),
            pool.submit(store.reorder_sidebar, "b", after_thread_id="d"),
        ]
        for result in results:
            result.result()

    assert [item["thread_id"] for item in store.list_session_summaries()] == [
        "a",
        "d",
        "b",
        "c",
    ]
    assert not store._sidebar_reorder_journal_path.exists()


def test_fork_creates_independent_snapshot_with_parent_provenance(tmp_path):
    store = SessionStore(tmp_path / "sessions")
    store.save(
        "source-thread",
        [{"id": "one", "role": "user", "content": "original"}],
        {"project_context": {"project_name": "Bigbox"}},
    )
    assert store.compare_and_swap_summary(
        "source-thread",
        0,
        {"text": "source summary", "covers_message_ids": ["one"], "revision": 1},
    )
    store.update_metadata(
        "source-thread",
        title="Release task",
        pinned=True,
        archived=True,
    )
    store.set_collaboration_mode("source-thread", "plan")

    forked = store.fork("source-thread", "fork-thread")

    assert forked is not None
    assert forked["thread_id"] == "fork-thread"
    assert forked["metadata"]["title"] == "Release task（分支）"
    assert forked["metadata"]["pinned"] is False
    assert forked["metadata"]["archived"] is False
    assert forked["metadata"]["parent_thread_id"] == "source-thread"
    assert forked["metadata"]["forked_at"]
    assert forked["metadata"]["collaboration_mode"] == "plan"
    assert forked["metadata"]["collaboration_mode_source"] == "user"
    assert forked["messages"] == store.load("source-thread")["messages"]
    assert forked["state"] == store.load("source-thread")["state"]
    assert forked["summary"] == store.load("source-thread")["summary"]

    store.save(
        "fork-thread",
        [*forked["messages"], {"id": "two", "role": "assistant", "content": "fork only"}],
        forked["state"],
    )
    assert [item["id"] for item in store.load("source-thread")["messages"]] == ["one"]


def test_collaboration_mode_is_durable_and_can_create_empty_task(tmp_path):
    store = SessionStore(tmp_path / "sessions")

    planned = store.set_collaboration_mode("new-plan", "plan")

    assert planned["messages"] == []
    assert store.load("new-plan")["metadata"]["collaboration_mode"] == "plan"
    assert store.load("new-plan")["metadata"]["collaboration_mode_source"] == "user"
    assert store.set_collaboration_mode("new-plan", "build")["metadata"][
        "collaboration_mode"
    ] == "build"
    try:
        store.set_collaboration_mode("new-plan", "unsafe")
    except ValueError:
        pass
    else:
        raise AssertionError("invalid collaboration mode should be rejected")


def test_task_permissions_are_durable_clearable_and_inherited_by_fork(tmp_path):
    store = SessionStore(tmp_path / "sessions")
    policy = {
        "roots": [],
        "denied_paths": ["private/**"],
        "read_only_paths": [],
        "allowed_commands": [],
        "denied_commands": [],
        "rules_status": "current",
        "revision": "revision-one",
    }

    saved = store.set_task_permissions("permission-task", policy)
    forked = store.fork("permission-task", "permission-fork")

    assert saved["metadata"]["task_permissions"] == policy
    assert saved["metadata"]["task_permissions_updated_at"]
    assert forked is not None
    assert forked["metadata"]["task_permissions"] == policy
    cleared = store.clear_task_permissions("permission-task")
    assert cleared["metadata"]["task_permissions"]["denied_paths"] == []
    assert store.load("permission-fork")["metadata"]["task_permissions"] == policy


def test_project_default_never_overwrites_user_mode_override(tmp_path):
    store = SessionStore(tmp_path / "sessions")
    project = tmp_path / "project"
    project.mkdir()

    resolved = store.resolve_collaboration_mode(
        "project-task",
        project_default="plan",
        project_path=str(project),
    )
    assert resolved["metadata"]["collaboration_mode"] == "plan"
    assert resolved["metadata"]["collaboration_mode_source"] == "project"
    assert resolved["metadata"]["collaboration_mode_project_path"] == str(project.resolve())

    store.set_collaboration_mode("project-task", "build")
    preserved = store.resolve_collaboration_mode(
        "project-task",
        project_default="plan",
        project_path=str(project),
    )
    assert preserved["metadata"]["collaboration_mode"] == "build"
    assert preserved["metadata"]["collaboration_mode_source"] == "user"


def test_fork_supports_custom_title_and_rejects_missing_or_existing_destination(tmp_path):
    store = SessionStore(tmp_path / "sessions")
    store.save("source-thread", [], {})
    store.save("existing-thread", [], {})

    custom = store.fork("source-thread", "custom-fork", title="Alternative plan")

    assert custom["metadata"]["title"] == "Alternative plan"
    assert store.fork("missing-thread", "unused-fork") is None
    try:
        store.fork("source-thread", "existing-thread")
    except FileExistsError:
        pass
    else:
        raise AssertionError("fork destination collision should fail")


def test_list_sessions_includes_forks_and_delete_leaves_content_free_tombstone(tmp_path):
    store = SessionStore(tmp_path / "sessions")
    store.save(
        "source-thread",
        [{"id": "one", "role": "user", "content": "sensitive task"}],
        {"agent": "work_agent"},
    )
    store.fork("source-thread", "fork-thread")
    store.update_metadata("source-thread", archived=True)

    assert {item["thread_id"] for item in store.list_sessions()} == {
        "source-thread",
        "fork-thread",
    }
    assert store.delete("source-thread") is True
    assert store.delete("source-thread") is False
    tombstone = store.load("source-thread")
    assert tombstone["metadata"]["deleted"] is True
    assert tombstone["metadata"]["deleted_at"]
    assert tombstone["messages"] == []
    assert tombstone["state"] == {}
    assert tombstone["summary"] == {}
    assert "sensitive task" not in store._path("source-thread").read_text(encoding="utf-8")
    assert [item["thread_id"] for item in store.list_sessions()] == ["fork-thread"]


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

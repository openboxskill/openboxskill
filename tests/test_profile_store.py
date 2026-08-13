"""Versioned user profile mutations are atomic, audited, and conflict-safe."""

from __future__ import annotations

import json
import threading

import pytest

from memory.profile_store import (
    ProfileConflictError,
    ProfileStore,
    ProfileValidationError,
)


def store(tmp_path) -> ProfileStore:
    return ProfileStore(tmp_path / "user_profile.json", tmp_path / "profile_events.jsonl")


def test_legacy_mapping_loads_at_revision_zero_and_migrates_on_first_write(tmp_path):
    path = tmp_path / "user_profile.json"
    path.write_text(json.dumps({"name": "大盒子"}, ensure_ascii=False), encoding="utf-8")
    profile = store(tmp_path)

    before = profile.snapshot()
    after = profile.update_field("preference", "简洁", expected_revision=0)
    envelope = json.loads(path.read_text(encoding="utf-8"))

    assert before.status == "legacy"
    assert before.values == {"name": "大盒子"}
    assert after.revision == 1
    assert after.values == {"name": "大盒子", "preference": "简洁"}
    assert envelope == {
        "schema_version": 1,
        "revision": 1,
        "values": after.values,
    }


def test_update_delete_and_noop_revision_semantics(tmp_path):
    profile = store(tmp_path)

    created = profile.update_field("name", "Bigbox", expected_revision=0)
    unchanged = profile.update_field("name", "Bigbox", expected_revision=1)
    deleted = profile.delete_field("name", expected_revision=1)
    missing = profile.delete_field("name", expected_revision=2)

    assert (created.status, created.revision) == ("applied", 1)
    assert (unchanged.status, unchanged.revision) == ("unchanged", 1)
    assert (deleted.status, deleted.revision, deleted.values) == ("applied", 2, {})
    assert (missing.status, missing.revision) == ("unchanged", 2)
    committed = [event for event in profile.events(20) if event["phase"] == "committed"]
    assert len(committed) == 2
    assert all("value" not in event for event in committed)


def test_stale_revision_is_rejected_without_writing(tmp_path):
    profile = store(tmp_path)
    profile.update_field("name", "Bigbox", expected_revision=0)
    before = (tmp_path / "user_profile.json").read_bytes()

    with pytest.raises(ProfileConflictError) as exc_info:
        profile.update_field("city", "合肥", expected_revision=0)

    assert exc_info.value.actual == 1
    assert (tmp_path / "user_profile.json").read_bytes() == before


def test_parallel_updates_with_same_revision_have_one_winner(tmp_path):
    profile = store(tmp_path)
    barrier = threading.Barrier(2)
    outcomes = []

    def update(field):
        barrier.wait()
        try:
            outcomes.append(profile.update_field(field, True, expected_revision=0).status)
        except ProfileConflictError:
            outcomes.append("conflict")

    workers = [threading.Thread(target=update, args=(field,)) for field in ("a", "b")]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join()

    assert sorted(outcomes) == ["applied", "conflict"]
    assert profile.snapshot().revision == 1
    assert len(profile.snapshot().values) == 1


def test_revision_and_values_survive_a_fresh_store_instance(tmp_path):
    first_process = store(tmp_path)
    first_process.update_field("name", "Bigbox", expected_revision=0)
    first_process.update_field("preferences", {"style": "简洁"}, expected_revision=1)

    restarted_process = store(tmp_path)
    snapshot = restarted_process.snapshot()

    assert snapshot.revision == 2
    assert snapshot.values == {"name": "Bigbox", "preferences": {"style": "简洁"}}
    assert restarted_process.events(1)[0]["phase"] == "committed"


def test_secret_field_names_rejected_and_embedded_secret_values_redacted(tmp_path):
    profile = store(tmp_path)
    secret = "sk-abcdefghijklmnopqrstuvwxyz123456"

    with pytest.raises(ProfileValidationError):
        profile.update_field("api_key", secret)
    saved = profile.update_field("setup_note", f"token={secret}")

    persisted = (tmp_path / "user_profile.json").read_text(encoding="utf-8")
    audit = (tmp_path / "profile_events.jsonl").read_text(encoding="utf-8")
    assert secret not in persisted + audit
    assert saved.values["setup_note"] == "token=[REDACTED]"


def test_non_finite_numbers_are_rejected_as_invalid_json(tmp_path):
    profile = store(tmp_path)

    with pytest.raises(ProfileValidationError):
        profile.update_field("score", float("nan"))

    assert profile.snapshot().revision == 0


def test_failed_atomic_replace_preserves_original_and_leaves_prepared_audit(
    monkeypatch,
    tmp_path,
):
    profile = store(tmp_path)
    profile.update_field("name", "before")
    before = (tmp_path / "user_profile.json").read_bytes()
    monkeypatch.setattr(
        "memory.profile_store.os.replace",
        lambda *_args: (_ for _ in ()).throw(OSError("disk unavailable")),
    )

    with pytest.raises(OSError):
        profile.update_field("name", "after", expected_revision=1)

    assert (tmp_path / "user_profile.json").read_bytes() == before
    assert profile.events(1)[0]["phase"] == "prepared"


def test_snapshot_recovers_missing_commit_audit_after_published_envelope(tmp_path):
    path = tmp_path / "user_profile.json"
    path.write_text(
        json.dumps({"schema_version": 1, "revision": 3, "values": {"name": "Bigbox"}}),
        encoding="utf-8",
    )
    profile = store(tmp_path)

    snapshot = profile.snapshot()

    assert snapshot.revision == 3
    assert profile.events(1)[0]["phase"] == "recovered_commit"
    assert profile.events(1)[0]["revision"] == 3


def test_unreadable_existing_profile_is_not_overwritten(tmp_path):
    path = tmp_path / "user_profile.json"
    path.write_text("{broken", encoding="utf-8")
    profile = store(tmp_path)

    assert profile.snapshot().status == "unavailable"
    with pytest.raises(ProfileValidationError):
        profile.update_field("name", "Bigbox")
    assert path.read_text(encoding="utf-8") == "{broken"

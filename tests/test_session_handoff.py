import hashlib
import json
from copy import deepcopy

import pytest

from capabilities.task_permissions import empty_task_permission_policy
from context.session_store import SessionStore
from core.session_handoff import (
    SessionHandoffError,
    build_handoff_bundle,
    destination_thread_id,
    verify_handoff_bundle,
)


def _bundle():
    host_id = "host_" + "1" * 32
    return build_handoff_bundle(
        {
            "thread_id": "source-task",
            "messages": [
                {"id": "u1", "role": "user", "content": "检查项目"},
                {"id": "tool", "role": "tool", "content": "C:/secret"},
                {"id": "a1", "role": "assistant", "content": "已检查"},
            ],
            "metadata": {
                "title": "源任务",
                "collaboration_mode": "build",
                "task_permissions": {"roots": ["C:/private"]},
            },
            "state": {"execution_trace": [{"path": "C:/private"}]},
            "summary": {"private": "C:/summary"},
            "updated_at": "2026-08-12T00:00:00+00:00",
        },
        source_host_id=host_id,
        project_context={
            "project_id": "project_" + "2" * 32,
            "project_host_id": host_id,
            "portable_key": "git_" + "3" * 64,
            "relative_path": "src",
            "selected_files": ["src/main.py"],
            "project_path": "C:/private/project",
        },
    )


def test_handoff_bundle_contains_only_public_portable_content():
    bundle = _bundle()

    assert verify_handoff_bundle(bundle) == bundle
    assert bundle["session"]["messages"] == [
        {"role": "user", "content": "检查项目"},
        {"role": "assistant", "content": "已检查"},
    ]
    assert "C:/" not in str(bundle)
    assert "task_permissions" not in str(bundle)
    assert "execution_trace" not in str(bundle)
    assert "summary" not in str(bundle)


def test_handoff_bundle_rejects_tampering_and_escaping_paths():
    tampered = deepcopy(_bundle())
    tampered["session"]["messages"][0]["content"] = "changed"
    with pytest.raises(SessionHandoffError, match="integrity"):
        verify_handoff_bundle(tampered)

    with pytest.raises(SessionHandoffError, match="relative"):
        build_handoff_bundle(
            {
                "thread_id": "source",
                "messages": [],
                "metadata": {},
                "updated_at": None,
            },
            source_host_id="host_" + "1" * 32,
            project_context={
                "project_id": "project_" + "2" * 32,
                "project_host_id": "host_" + "1" * 32,
                "portable_key": "git_" + "3" * 64,
                "relative_path": "../escape",
            },
        )


def test_handoff_bundle_is_byte_bounded_and_rejects_signed_field_smuggling():
    bundle = _bundle()
    bundle["session"]["messages"] = [
        {"role": "user", "content": "测" * 50_000}
        for _ in range(200)
    ]
    rebuilt = build_handoff_bundle(
        {
            "thread_id": "large-source",
            "messages": bundle["session"]["messages"],
            "metadata": {},
            "updated_at": None,
        },
        source_host_id=bundle["source_host_id"],
        project_context={
            "project_id": bundle["project"]["project_id"],
            "project_host_id": bundle["project"]["host_id"],
            "portable_key": bundle["project"]["portable_key"],
        },
    )
    assert len(str(rebuilt).encode("utf-8")) < 1_000_000
    assert verify_handoff_bundle(rebuilt) == rebuilt

    smuggled = deepcopy(_bundle())
    smuggled["session"]["checkpoint"] = {"path": "C:/private"}
    canonical = lambda value: json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode()
    snapshot = {
        key: smuggled[key]
        for key in ("source_host_id", "source_thread_id", "session", "project")
    }
    smuggled["source_revision"] = hashlib.sha256(canonical(snapshot)).hexdigest()
    smuggled["transfer_id"] = "handoff_" + hashlib.sha256(
        (
            f"{smuggled['source_host_id']}\0{smuggled['source_thread_id']}\0"
            f"{smuggled['source_revision']}"
        ).encode()
    ).hexdigest()
    unsigned = {key: value for key, value in smuggled.items() if key != "integrity_sha256"}
    smuggled["integrity_sha256"] = hashlib.sha256(canonical(unsigned)).hexdigest()
    with pytest.raises(SessionHandoffError, match="unsupported content"):
        verify_handoff_bundle(smuggled)


def test_handoff_import_is_plan_mode_permission_empty_and_idempotent(tmp_path):
    bundle = _bundle()
    store = SessionStore(tmp_path / "sessions")
    project_context = {
        "project_name": "local",
        "project_path": str(tmp_path),
        "project_id": "project_local",
        "relative_path": "src",
        "selected_files": [],
    }
    thread_id = destination_thread_id(bundle)

    first, created = store.import_handoff(
        thread_id,
        bundle=bundle,
        project_context=project_context,
    )
    second, created_again = store.import_handoff(
        thread_id,
        bundle=bundle,
        project_context=project_context,
    )

    assert created is True
    assert created_again is False
    assert second == first
    assert first["metadata"]["collaboration_mode"] == "plan"
    assert first["metadata"]["handoff_source_mode"] == "build"
    assert first["metadata"]["task_permissions"] == empty_task_permission_policy()
    assert first["state"]["collaboration_mode"] == "plan"
    assert len(first["messages"]) == 2
    assert len(store.list_sessions()) == 1

    conflicting = deepcopy(bundle)
    conflicting["source_revision"] = "f" * 64
    with pytest.raises(FileExistsError):
        store.import_handoff(
            thread_id,
            bundle=conflicting,
            project_context=project_context,
        )

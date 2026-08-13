import hashlib
import json
import subprocess
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from capabilities.manager import CapabilityManager
from config.settings import Settings
from core.guidance_sync import (
    GuidanceSyncBindingRequired,
    GuidanceSyncConflictError,
    GuidanceSyncError,
    GuidanceSyncService,
    build_guidance_bundle,
    rule_sha256,
    verify_guidance_bundle,
)
from core.project_guidance import ProjectGuidanceLoader
from core.project_guidance_editor import ProjectGuidanceEditor
from core.project_identities import ProjectIdentityStore
from core.project_profiles import ProjectProfileStore
from mobile.connector.bigbox_adapter import BigboxAdapter
from web.app import create_app

ORIGIN = "https://example.com/team/shared-rules.git"
PORTABLE = "git_" + hashlib.sha256(b"example.com/team/shared-rules").hexdigest()


def _git_origin(url: str):
    return subprocess.CompletedProcess([], 0, f"{url}\n", "")


@pytest.fixture
def hosts(tmp_path, monkeypatch):
    monkeypatch.setattr(
        subprocess, "run", lambda *_args, **_kwargs: _git_origin(ORIGIN)
    )

    def make(name: str) -> SimpleNamespace:
        project = tmp_path / name
        project.mkdir()
        (project / ".git").mkdir()
        identities = ProjectIdentityStore(tmp_path / f"{name}-identities.sqlite")
        profiles = ProjectProfileStore(tmp_path / f"{name}-profiles.sqlite")
        sync = GuidanceSyncService(
            tmp_path / f"{name}-sync.sqlite",
            identities=identities,
            profiles=profiles,
        )
        editor = ProjectGuidanceEditor(
            ProjectGuidanceLoader(global_directory=tmp_path / f"{name}-global")
        )
        return SimpleNamespace(
            project=project,
            identities=identities,
            profiles=profiles,
            sync=sync,
            editor=editor,
        )

    return SimpleNamespace(a=make("host-a"), b=make("host-b"))


def _bind(source: SimpleNamespace, target: SimpleNamespace) -> None:
    source_identity = source.identities.get_or_create(source.project)
    target_identity = target.identities.get_or_create(target.project)
    target.identities.bind_external(
        source_host_id=source.identities.host_id(),
        source_project_id=source_identity["project_id"],
        portable_key=source_identity["portable_key"],
        local_project_id=target_identity["project_id"],
    )


def _seed_history(host: SimpleNamespace, *versions: bytes) -> None:
    target = host.editor.target(host.project, host.project, "AGENTS.md")
    host.profiles.record_guidance_versions(
        host.project,
        thread_id="seed",
        target_path=target,
        versions=[(rule_sha256(item.decode()), item) for item in versions],
    )


def test_fast_forward_round_trip_writes_through_editor_chain(hosts):
    a, b = hosts.a, hosts.b
    (a.project / "AGENTS.md").write_text("rule v2\n", encoding="utf-8")
    _seed_history(a, b"rule v1\n")
    (b.project / "AGENTS.md").write_text("rule v1\n", encoding="utf-8")
    bundle = a.sync.export_bundle(
        a.project,
        base_sha256=rule_sha256("rule v1\n"),
        share_content="rule v2\n",
    )
    _bind(a, b)

    record = b.sync.import_bundle(bundle)
    assert record["merge_status"] == "fast_forward"
    assert record["status"] == "pending"
    assert record["base_sha256"] == rule_sha256("rule v1\n")

    result = b.sync.commit(record["import_id"], editor=b.editor, thread_id="sync-1")

    assert result["result_code"] == "fast_forward_applied"
    assert result["changed"] is True
    assert (b.project / "AGENTS.md").read_text(encoding="utf-8") == "rule v2\n"
    target_b = b.editor.target(b.project, b.project, "AGENTS.md")
    assert len(b.profiles.guidance_versions(b.project, target_b)) == 2
    receipt = b.sync.receipts()[0]
    assert receipt["result_code"] == "fast_forward_applied"
    assert receipt["portable_key"] == PORTABLE


def test_imports_and_receipts_survive_service_restart(hosts, tmp_path):
    a, b = hosts.a, hosts.b
    (a.project / "AGENTS.md").write_text("rule v2\n", encoding="utf-8")
    _seed_history(a, b"rule v1\n")
    (b.project / "AGENTS.md").write_text("rule v1\n", encoding="utf-8")
    bundle = a.sync.export_bundle(
        a.project,
        base_sha256=rule_sha256("rule v1\n"),
        share_content="rule v2\n",
    )
    _bind(a, b)
    pending = b.sync.import_bundle(bundle)
    assert pending["status"] == "pending"

    # Process restart: a fresh service on the same database must recover the
    # pending import with the same idempotent identity.
    reopened = GuidanceSyncService(
        tmp_path / "host-b-sync.sqlite",
        identities=b.identities,
        profiles=b.profiles,
    )
    recovered = reopened.import_record(pending["import_id"])
    assert recovered is not None
    assert recovered["status"] == "pending"
    assert recovered["merge_status"] == "fast_forward"
    retried = reopened.import_bundle(bundle)
    assert retried["import_id"] == pending["import_id"]

    result = reopened.commit(pending["import_id"], editor=b.editor, thread_id="sync-1")
    assert result["result_code"] == "fast_forward_applied"

    reopened_again = GuidanceSyncService(
        tmp_path / "host-b-sync.sqlite",
        identities=b.identities,
        profiles=b.profiles,
    )
    final = reopened_again.import_record(pending["import_id"])
    assert final["status"] == "applied"
    receipts = reopened_again.receipts()
    assert len(receipts) == 1
    assert receipts[0]["result_code"] == "fast_forward_applied"
    assert receipts[0]["portable_key"] == PORTABLE


def test_no_common_base_requires_explicit_resolution(hosts):
    a, b = hosts.a, hosts.b
    bundle = a.sync.export_bundle(
        a.project, base_current=True, share_content="remote rules\n"
    )
    assert bundle["base_sha256"] is None
    (b.project / "AGENTS.md").write_text("local rules\n", encoding="utf-8")
    _bind(a, b)

    record = b.sync.import_bundle(bundle)
    assert record["merge_status"] == "no_common_base"
    with pytest.raises(GuidanceSyncError, match="resolved content"):
        b.sync.commit(record["import_id"], editor=b.editor, thread_id="sync-2")

    result = b.sync.commit(
        record["import_id"],
        editor=b.editor,
        thread_id="sync-2",
        resolved_content="merged rules\n",
    )
    assert result["result_code"] == "no_common_base_resolved_applied"
    assert (b.project / "AGENTS.md").read_text(encoding="utf-8") == "merged rules\n"


def test_bilateral_conflict_blocks_and_never_writes_before_resolution(hosts):
    a, b = hosts.a, hosts.b
    (a.project / "AGENTS.md").write_text("rule v2\n", encoding="utf-8")
    _seed_history(a, b"rule v1\n")
    (b.project / "AGENTS.md").write_text("rule v1 local\n", encoding="utf-8")
    bundle = a.sync.export_bundle(
        a.project,
        base_sha256=rule_sha256("rule v1\n"),
        share_content="rule v2\n",
    )
    _bind(a, b)

    record = b.sync.import_bundle(bundle)

    assert record["merge_status"] == "conflict"
    conflict = record["conflict"]
    assert "ours/AGENTS.md" in conflict["unified_diff"]
    assert "theirs/AGENTS.md" in conflict["unified_diff"]
    block = conflict["blocks"][0]
    assert block["ours_lines"] == ["rule v1 local"]
    assert block["theirs_lines"] == ["rule v2"]
    assert block["base_lines"] is None
    assert (b.project / "AGENTS.md").read_text(encoding="utf-8") == "rule v1 local\n"
    with pytest.raises(GuidanceSyncError, match="resolved content"):
        b.sync.commit(record["import_id"], editor=b.editor, thread_id="sync-3")

    result = b.sync.commit(
        record["import_id"],
        editor=b.editor,
        thread_id="sync-3",
        resolved_content="rule v2 merged\n",
    )
    assert result["result_code"] == "conflict_resolved_applied"
    assert (b.project / "AGENTS.md").read_text(encoding="utf-8") == "rule v2 merged\n"


def test_import_requires_explicit_binding_and_fails_closed_on_ambiguity(
    hosts, tmp_path, monkeypatch
):
    a, b = hosts.a, hosts.b
    bundle = a.sync.export_bundle(
        a.project, base_current=True, share_content="shared rule\n"
    )
    second = tmp_path / "host-b-second"
    second.mkdir()
    (second / ".git").mkdir()
    b.identities.get_or_create(b.project)
    b.identities.get_or_create(second)

    with pytest.raises(GuidanceSyncBindingRequired) as excinfo:
        b.sync.import_bundle(bundle)

    assert excinfo.value.portable_key == PORTABLE
    assert str(b.project.resolve()) in excinfo.value.candidates
    assert str(second.resolve()) in excinfo.value.candidates
    assert b.sync.imports() == []


def test_same_bundle_retry_is_idempotent(hosts):
    a, b = hosts.a, hosts.b
    (a.project / "AGENTS.md").write_text("rule v2\n", encoding="utf-8")
    _seed_history(a, b"rule v1\n")
    (b.project / "AGENTS.md").write_text("rule v1\n", encoding="utf-8")
    bundle = a.sync.export_bundle(
        a.project,
        base_sha256=rule_sha256("rule v1\n"),
        share_content="rule v2\n",
    )
    _bind(a, b)

    first = b.sync.import_bundle(bundle)
    second = b.sync.import_bundle(bundle)
    assert first["import_id"] == second["import_id"]
    assert len(b.sync.imports()) == 1

    b.sync.commit(first["import_id"], editor=b.editor, thread_id="sync-4")
    reapplied = b.sync.import_bundle(bundle)
    assert reapplied["status"] == "applied"
    assert (b.project / "AGENTS.md").read_text(encoding="utf-8") == "rule v2\n"
    receipts = [
        item for item in b.sync.receipts() if item["import_id"] == first["import_id"]
    ]
    assert len(receipts) == 1


def test_interrupted_import_can_resume_or_be_discarded(hosts):
    a, b = hosts.a, hosts.b
    (a.project / "AGENTS.md").write_text("rule v2\n", encoding="utf-8")
    _seed_history(a, b"rule v1\n")
    (b.project / "AGENTS.md").write_text("rule v1\n", encoding="utf-8")
    bundle = a.sync.export_bundle(
        a.project,
        base_sha256=rule_sha256("rule v1\n"),
        share_content="rule v2\n",
    )
    _bind(a, b)

    pending = b.sync.import_bundle(bundle)
    resumed = b.sync.import_bundle(bundle)
    assert resumed["import_id"] == pending["import_id"]
    assert resumed["status"] == "pending"

    discarded = b.sync.discard_import(pending["import_id"])
    assert discarded["status"] == "discarded"
    with pytest.raises(GuidanceSyncError, match="discarded"):
        b.sync.commit(pending["import_id"], editor=b.editor, thread_id="sync-5")
    assert (b.project / "AGENTS.md").read_text(encoding="utf-8") == "rule v1\n"
    assert b.sync.receipts()[0]["result_code"] == "discarded"


def test_concurrent_local_edit_returns_conflict_without_overwrite(hosts):
    a, b = hosts.a, hosts.b
    (a.project / "AGENTS.md").write_text("rule v2\n", encoding="utf-8")
    _seed_history(a, b"rule v1\n")
    (b.project / "AGENTS.md").write_text("rule v1\n", encoding="utf-8")
    bundle = a.sync.export_bundle(
        a.project,
        base_sha256=rule_sha256("rule v1\n"),
        share_content="rule v2\n",
    )
    _bind(a, b)
    record = b.sync.import_bundle(bundle)

    (b.project / "AGENTS.md").write_text("concurrent local edit\n", encoding="utf-8")
    with pytest.raises(GuidanceSyncConflictError, match="changed since the import"):
        b.sync.commit(record["import_id"], editor=b.editor, thread_id="sync-6")
    assert (b.project / "AGENTS.md").read_text(encoding="utf-8") == (
        "concurrent local edit\n"
    )


def test_up_to_date_import_needs_no_write(hosts):
    a, b = hosts.a, hosts.b
    (a.project / "AGENTS.md").write_text("same rule\n", encoding="utf-8")
    (b.project / "AGENTS.md").write_text("same rule\n", encoding="utf-8")
    bundle = a.sync.export_bundle(a.project, base_current=True)
    _bind(a, b)

    record = b.sync.import_bundle(bundle)
    assert record["merge_status"] == "up_to_date"
    assert record["status"] == "applied"
    with pytest.raises(GuidanceSyncError, match="applied"):
        b.sync.commit(record["import_id"], editor=b.editor, thread_id="sync-7")
    assert b.sync.receipts()[0]["result_code"] == "up_to_date"


def test_receipts_are_value_free(hosts):
    a, b = hosts.a, hosts.b
    bundle = a.sync.export_bundle(
        a.project, base_current=True, share_content="secret rule body\n"
    )
    _bind(a, b)
    record = b.sync.import_bundle(bundle)
    assert record["status"] == "pending"
    b.sync.discard_import(record["import_id"])

    receipts = a.sync.receipts() + b.sync.receipts()
    assert receipts
    serialized = json.dumps(receipts, ensure_ascii=False)
    assert "secret rule body" not in serialized
    assert str(a.project) not in serialized
    assert str(b.project) not in serialized
    for receipt in receipts:
        assert set(receipt) == {
            "receipt_id",
            "import_id",
            "direction",
            "source_host_id",
            "source_project_id",
            "portable_key",
            "local_host_id",
            "local_portable_key",
            "relative_path",
            "result_code",
            "created_at",
        }


def test_crlf_and_filename_case_normalize_before_hashing(hosts):
    a, b = hosts.a, hosts.b
    (a.project / "AGENTS.md").write_bytes(b"rule v2\r\n")
    _seed_history(a, b"rule v1\r\n")
    (b.project / "AGENTS.md").write_bytes(b"rule v1\r\n")
    bundle = a.sync.export_bundle(
        a.project,
        relative_path="agents.md",
        base_sha256=rule_sha256("rule v1\r\n"),
        share_content="rule v2\r\n",
    )
    assert bundle["project"]["relative_path"] == "AGENTS.md"
    assert bundle["content"] == "rule v2\n"
    _bind(a, b)

    record = b.sync.import_bundle(bundle)
    assert record["merge_status"] == "fast_forward"
    b.sync.commit(record["import_id"], editor=b.editor, thread_id="sync-8")
    assert (b.project / "AGENTS.md").read_bytes() == b"rule v2\n"


def test_tampered_bundle_fails_integrity(hosts):
    a = hosts.a
    (a.project / "AGENTS.md").write_text("rule v2\n", encoding="utf-8")
    bundle = a.sync.export_bundle(a.project, base_current=True)
    tampered = {**bundle, "content": "tampered rule\n"}
    with pytest.raises(GuidanceSyncError, match="integrity"):
        verify_guidance_bundle(tampered)
    tampered_project = {**bundle, "project": {**bundle["project"], "host_id": "host_" + "0" * 32}}
    with pytest.raises(GuidanceSyncError, match="integrity"):
        verify_guidance_bundle(tampered_project)


def _sync_client(tmp_path, monkeypatch):
    project = tmp_path / "sync-project"
    project.mkdir()
    (project / ".git").mkdir()
    (project / "pyproject.toml").write_text("[project]\nname='sync'\n", encoding="utf-8")
    monkeypatch.setattr(
        subprocess, "run", lambda *_args, **_kwargs: _git_origin(ORIGIN)
    )
    settings = Settings(
        _env_file=None,
        llm_provider="local",
        memory_backend="local",
        agent_workspace=project,
        bigbox_memory_dir=tmp_path / "data",
        goal_continuation_enabled=False,
    )
    capabilities = CapabilityManager(
        tmp_path / "capabilities.json",
        skill_roots=[],
        runtime_workspace=project,
        plugin_roots=[],
        managed_plugin_root=tmp_path / "plugins",
    )
    client = TestClient(
        create_app(settings, env_path=tmp_path / ".env", capability_manager=capabilities)
    )
    return client, project


def _remote_bundle(content: str, *, base_sha256: str | None = None) -> dict:
    return build_guidance_bundle(
        source_host_id="host_" + "a" * 32,
        source_project_id="project_" + "b" * 32,
        portable_key=PORTABLE,
        relative_path="AGENTS.md",
        base_sha256=base_sha256,
        local_sha256=None,
        content=content,
    )


def test_web_sync_round_trip_stays_inside_editor_chain(tmp_path, monkeypatch):
    client, project = _sync_client(tmp_path, monkeypatch)
    source_host = "host_" + "a" * 32
    source_project = "project_" + "b" * 32
    with client:
        local = next(
            item for item in client.get("/api/projects").json()["items"] if item["current"]
        )
        assert local["portable_key"] == PORTABLE
        bundle = _remote_bundle("synced rule\n")

        unbound = client.post(
            "/api/projects/guidance/sync/imports", json={"bundle": bundle}
        )
        assert unbound.status_code == 409
        detail = unbound.json()["detail"]
        assert detail["code"] == "guidance_binding_required"
        assert detail["requires_selection"] is True
        assert [item["project_id"] for item in detail["items"]] == [
            local["project_id"]
        ]

        bound = client.post(
            "/api/projects/bindings",
            json={
                "source_host_id": source_host,
                "source_project_id": source_project,
                "portable_key": PORTABLE,
                "local_project_id": local["project_id"],
                "confirmed": True,
            },
        )
        assert bound.status_code == 201

        imported = client.post(
            "/api/projects/guidance/sync/imports", json={"bundle": bundle}
        )
        assert imported.status_code == 201
        record = imported.json()["import"]
        assert record["merge_status"] == "fast_forward"
        assert record["status"] == "pending"
        retry = client.post(
            "/api/projects/guidance/sync/imports", json={"bundle": bundle}
        )
        assert retry.json()["import"]["import_id"] == record["import_id"]

        client.put(
            "/api/projects/profile",
            json={"project_path": str(project), "default_mode": "plan"},
        )
        plan_commit = client.post(
            f"/api/projects/guidance/sync/imports/{record['import_id']}/commit",
            json={"thread_id": "sync-plan", "confirmed": True},
        )
        client.put(
            "/api/projects/profile",
            json={"project_path": str(project), "default_mode": "build"},
        )

        client.put("/api/sessions/sync-readonly/mode", json={"mode": "build"})
        client.put(
            "/api/sessions/sync-readonly/permissions",
            json={
                "roots": [str(project)],
                "denied_paths": [],
                "read_only_paths": ["AGENTS.md"],
                "allowed_commands": [],
                "denied_commands": [],
            },
        )
        readonly_commit = client.post(
            f"/api/projects/guidance/sync/imports/{record['import_id']}/commit",
            json={"thread_id": "sync-readonly", "confirmed": True},
        )

        committed = client.post(
            f"/api/projects/guidance/sync/imports/{record['import_id']}/commit",
            json={"thread_id": "sync-build", "confirmed": True},
        )

        stale_bundle = _remote_bundle(
            "synced rule v2\n", base_sha256=rule_sha256("synced rule\n")
        )
        stale_record = client.post(
            "/api/projects/guidance/sync/imports", json={"bundle": stale_bundle}
        ).json()["import"]
        assert stale_record["merge_status"] == "fast_forward"
        (project / "AGENTS.md").write_text("concurrent edit\n", encoding="utf-8")
        stale_commit = client.post(
            f"/api/projects/guidance/sync/imports/{stale_record['import_id']}/commit",
            json={"thread_id": "sync-stale", "confirmed": True},
        )

        history = client.get(
            "/api/projects/guidance/history",
            params={
                "project_path": str(project),
                "relative_path": ".",
                "filename": "AGENTS.md",
            },
        )
        receipts = client.get("/api/projects/guidance/sync/receipts")

    assert plan_commit.status_code == 403
    assert readonly_commit.status_code == 403
    assert readonly_commit.json()["detail"]["code"] == "path_read_only"
    assert not (project / "AGENTS.md").exists() or committed.status_code == 200
    assert committed.status_code == 200
    assert committed.json()["result_code"] == "fast_forward_applied"
    assert committed.json()["receipt"]["relative_path"] == "AGENTS.md"
    assert (project / "AGENTS.md").read_text(encoding="utf-8") == "concurrent edit\n"
    assert stale_commit.status_code == 409
    assert history.status_code == 200
    assert history.json()["count"] >= 1
    payload = json.dumps(receipts.json(), ensure_ascii=False)
    assert receipts.status_code == 200
    assert str(project) not in payload
    assert "synced rule" not in payload


def test_mobile_guidance_sync_projection_is_whitelisted():
    get_calls = []
    post_calls = []
    dirty_record = {
        "import_id": "guidance_sync_" + "1" * 64,
        "source_host_id": "host_" + "2" * 32,
        "source_project_id": "project_" + "3" * 32,
        "local_project_id": "project_" + "4" * 32,
        "portable_key": "git_" + "5" * 64,
        "relative_path": "AGENTS.md",
        "merge_status": "conflict",
        "status": "pending",
        "content": "their rule body",
        "conflict": {"blocks": [{"ours_lines": ["ours"]}]},
        "local_path": r"C:\private\checkout",
    }

    def get(url):
        get_calls.append(url)
        if url.endswith("/receipts"):
            return {
                "items": [
                    {
                        "receipt_id": "guidance_sync_receipt_1",
                        "direction": "import",
                        "result_code": "fast_forward_applied",
                        "relative_path": "AGENTS.md",
                        "portable_key": "git_" + "5" * 64,
                        "local_host_id": "host_" + "6" * 32,
                        "content": "must not leak",
                        "local_path": r"C:\private\checkout",
                    }
                ],
                "count": 1,
            }
        if url.endswith(f"/imports/{dirty_record['import_id']}"):
            return {"import": dict(dirty_record)}
        return {"items": [dict(dirty_record)], "count": 1}

    def post(url, payload):
        post_calls.append((url, payload))
        return {
            "import_id": dirty_record["import_id"],
            "merge_status": "conflict",
            "result_code": "conflict_resolved_applied",
            "changed": True,
            "after_sha256": "7" * 64,
            "receipt": {
                "receipt_id": "guidance_sync_receipt_2",
                "direction": "import",
                "result_code": "conflict_resolved_applied",
                "relative_path": "AGENTS.md",
                "local_path": r"C:\private\checkout",
            },
        }

    adapter = BigboxAdapter(post_json=post, get_json=get)
    listed = adapter.invoke({"type": "guidance_sync_imports_request"})
    single = adapter.invoke(
        {"type": "guidance_sync_import_request", "import_id": dirty_record["import_id"]}
    )
    receipts = adapter.invoke({"type": "guidance_sync_receipts_request"})
    committed = adapter.invoke(
        {
            "type": "guidance_sync_commit",
            "import_id": dirty_record["import_id"],
            "thread_id": "phone",
            "resolved_content": "merged rule\n",
            "confirmed": True,
        }
    )
    adapter.invoke(
        {
            "type": "guidance_sync_discard",
            "import_id": dirty_record["import_id"],
            "confirmed": True,
        }
    )

    item = listed["items"][0]
    assert item["merge_status"] == "conflict"
    assert "content" not in item
    assert "conflict" not in item
    assert "local_project_id" not in item
    assert "C:\\private" not in json.dumps(listed)
    assert single["import"]["content"] == "their rule body"
    assert "conflict" not in single["import"]
    assert "local_project_id" not in single["import"]
    receipt = receipts["items"][0]
    assert receipt["result_code"] == "fast_forward_applied"
    assert "content" not in receipt
    assert "local_path" not in receipt
    assert committed["result_code"] == "conflict_resolved_applied"
    assert "local_path" not in committed["receipt"]
    assert post_calls[0][0].endswith(
        f"/api/projects/guidance/sync/imports/{dirty_record['import_id']}/commit"
    )
    assert post_calls[0][1] == {
        "confirmed": True,
        "thread_id": "phone",
        "resolved_content": "merged rule\n",
    }
    assert post_calls[1][0].endswith(
        f"/api/projects/guidance/sync/imports/{dirty_record['import_id']}/discard"
    )
    assert post_calls[1][1] == {"confirmed": True}
    assert get_calls[0].endswith("/api/projects/guidance/sync/imports")

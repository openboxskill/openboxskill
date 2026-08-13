"""MemPalace physical erasure: capability probe, erase outbox, restore rules."""

from __future__ import annotations

import json
import subprocess
import sys

import pytest

from core.project_identities import ProjectIdentityStore
from memory.memory import MemoryManager, MemoryRestoreError, project_memory_scope
from memory.mempalace import MemPalaceMemory

_USER = "我们决定把微信公众号自动发布系统的技术栈从 Python 迁移到 Node.js，主要原因是统一前后端语言"
_AGENT = "已记录。迁移方案：采集和摘要模块保留 Python，微信 API 对接和 HTML 生成改用 Node.js，通过子进程调用衔接"


def make_backend(tmp_path, **kwargs) -> MemPalaceMemory:
    return MemPalaceMemory(
        wing="bigbox",
        inbox_dir=tmp_path / "inbox",
        outbox_dir=tmp_path / "outbox",
        erasure_dir=tmp_path / "erasure",
        background_ingest=False,
        **kwargs,
    )


def archive_one(backend: MemPalaceMemory, memory_id: str, project_id=None) -> None:
    backend.archive(
        _USER,
        "work_agent",
        {"result": _AGENT},
        metadata={
            "memory_id": memory_id,
            "scope": "project" if project_id else "global",
            "project_id": project_id,
        },
    )


def supported_bridge(calls: list, erase_result=None):
    def fake(operation, **values):
        calls.append((operation, values))
        if operation == "capabilities":
            return {"status": "supported", "delete_supported": True, "verified": True}
        if operation == "erase":
            return erase_result or {
                "result_code": "deleted",
                "deleted": 2,
                "ids_digest": "digest-abc",
            }
        raise AssertionError(f"unexpected operation {operation}")

    return fake


def add(memory: MemoryManager, marker: str, project_path=None) -> str:
    memory.add_conversation(
        f"请长期记住项目约定 {marker} 的具体内容，这是足够长且值得保存的约定细节。",
        "analysis",
        "knowledge_agent",
        {"status": "success", "result": f"已经记录明确约定 {marker} 的全部细节，后续会按此执行。"},
        thread_id=f"thread-{marker}",
        project_context={"project_path": str(project_path)} if project_path else None,
    )
    return memory.get_conversations()[-1]["memory_id"]


# ---------------------------------------------------------------------------
# Capability probe
# ---------------------------------------------------------------------------


def test_capability_probe_supported_is_cached(tmp_path, monkeypatch):
    backend = make_backend(tmp_path, python_executable=sys.executable)
    calls = []
    monkeypatch.setattr(backend, "_run_bridge_op", supported_bridge(calls))

    first = backend.capabilities()
    second = backend.capabilities()

    assert first["status"] == "supported"
    assert second["status"] == "supported"
    assert calls == [("capabilities", {})]
    forced = backend.capabilities(force=True)
    assert forced["status"] == "supported"
    assert len(calls) == 2


def test_capability_probe_unsupported_blocks_erase_without_retry(tmp_path, monkeypatch):
    backend = make_backend(tmp_path, python_executable=sys.executable)
    calls = []

    def fake(operation, **values):
        calls.append(operation)
        if operation == "capabilities":
            return {"status": "unsupported", "delete_supported": False}
        raise AssertionError("erase must not run when unsupported")

    monkeypatch.setattr(backend, "_run_bridge_op", fake)
    archive_one(backend, "mem_unsupported")
    backend.enqueue_erasure("mem_unsupported")

    assert backend.drain_erasure() == {"completed": 0, "failed": 1}
    event = backend.erasure_event("mem_unsupported")
    assert event["status"] == "unavailable"
    assert "erase" not in calls
    # Terminal state: later drains leave it untouched.
    assert backend.drain_erasure() == {"completed": 0, "failed": 0}
    assert backend.erasure_states()["mem_unsupported"] == "erase_unavailable"


def test_capability_probe_unavailable_when_bridge_fails(tmp_path, monkeypatch):
    backend = make_backend(tmp_path, python_executable=sys.executable)
    calls = []

    def fake(operation, **values):
        calls.append(operation)
        raise RuntimeError("bridge crashed")

    monkeypatch.setattr(backend, "_run_bridge_op", fake)

    first = backend.capabilities()
    assert first["status"] == "unavailable"
    assert "bridge crashed" in first["reason"]
    # Unavailable is never cached: the next call probes again.
    assert backend.capabilities()["status"] == "unavailable"
    assert calls == ["capabilities", "capabilities"]


def test_capability_probe_unavailable_without_sidecar(tmp_path, monkeypatch):
    monkeypatch.setattr(MemPalaceMemory, "is_available", staticmethod(lambda: False))
    backend = make_backend(tmp_path)

    result = backend.capabilities()

    assert result["status"] == "unavailable"
    assert result["reason"] == "sidecar_not_configured"


# ---------------------------------------------------------------------------
# Erase outbox
# ---------------------------------------------------------------------------


def test_erase_completes_with_content_free_receipt_and_is_idempotent(
    tmp_path, monkeypatch
):
    backend = make_backend(tmp_path, python_executable=sys.executable)
    archive_one(backend, "mem_erase")
    calls = []
    monkeypatch.setattr(backend, "_run_bridge_op", supported_bridge(calls))

    event = backend.enqueue_erasure("mem_erase")
    assert event["status"] == "pending"
    assert event["source_files"], "transcript must be located via memory_id"
    assert backend.drain_erasure() == {"completed": 1, "failed": 0}

    done = backend.erasure_event("mem_erase")
    assert done["status"] == "completed"
    receipt = done["receipt"]
    assert set(receipt) == {
        "memory_id",
        "scope",
        "project_id",
        "result_code",
        "deleted",
        "ids_digest",
        "completed_at",
    }
    assert receipt["result_code"] == "deleted"
    assert receipt["deleted"] == 2
    assert _USER not in json.dumps(done, ensure_ascii=False)

    # Completed events are never reprocessed; re-enqueue while pending is a no-op.
    assert backend.drain_erasure() == {"completed": 0, "failed": 0}
    assert backend.erasure_states()["mem_erase"] == "erased"


def test_erase_not_found_counts_as_completed(tmp_path, monkeypatch):
    backend = make_backend(tmp_path, python_executable=sys.executable)
    archive_one(backend, "mem_gone")
    calls = []
    monkeypatch.setattr(
        backend,
        "_run_bridge_op",
        supported_bridge(
            calls,
            erase_result={"result_code": "not_found", "deleted": 0, "ids_digest": "d"},
        ),
    )

    backend.enqueue_erasure("mem_gone")
    assert backend.drain_erasure() == {"completed": 1, "failed": 0}
    assert backend.erasure_event("mem_gone")["receipt"]["result_code"] == "not_found"
    assert backend.erasure_states()["mem_gone"] == "erased"


def test_erase_timeout_fails_then_retries_within_bounds(tmp_path, monkeypatch):
    backend = make_backend(tmp_path, python_executable=sys.executable)
    archive_one(backend, "mem_timeout")
    backend.enqueue_erasure("mem_timeout")

    def offline(operation, **values):
        if operation == "capabilities":
            return {"status": "supported", "delete_supported": True}
        raise TimeoutError("sidecar erase timed out")

    monkeypatch.setattr(backend, "_run_bridge_op", offline)
    assert backend.drain_erasure() == {"completed": 0, "failed": 1}
    event = backend.erasure_event("mem_timeout")
    assert event["status"] == "failed"
    assert "TimeoutError" in event["error"]

    for _ in range(backend._ERASURE_MAX_ATTEMPTS + 2):
        backend.drain_erasure()
    event = backend.erasure_event("mem_timeout")
    assert event["attempts"] == backend._ERASURE_MAX_ATTEMPTS
    assert event["status"] == "failed"

    calls = []
    monkeypatch.setattr(backend, "_run_bridge_op", supported_bridge(calls))
    backend._ERASURE_MAX_ATTEMPTS += 1  # operator intervention lifts the bound
    assert backend.drain_erasure() == {"completed": 1, "failed": 0}
    assert backend.erasure_event("mem_timeout")["status"] == "completed"


def test_interrupted_erasure_recovers_after_restart(tmp_path, monkeypatch):
    backend = make_backend(tmp_path, python_executable=sys.executable)
    archive_one(backend, "mem_crash")
    backend.enqueue_erasure("mem_crash")
    event_path = next((tmp_path / "erasure").glob("*.json"))
    event = json.loads(event_path.read_text(encoding="utf-8"))
    event["status"] = "processing"
    event["attempts"] = 1
    event_path.write_text(json.dumps(event), encoding="utf-8")

    restarted = make_backend(tmp_path, python_executable=sys.executable)
    calls = []
    monkeypatch.setattr(restarted, "_run_bridge_op", supported_bridge(calls))

    assert restarted.drain_erasure() == {"completed": 1, "failed": 0}
    recovered = restarted.erasure_event("mem_crash")
    assert recovered["status"] == "completed"
    assert recovered["attempts"] == 2
    assert recovered["receipt"]["result_code"] == "deleted"


def test_enqueue_erasure_is_idempotent_while_in_flight(tmp_path, monkeypatch):
    backend = make_backend(tmp_path, python_executable=sys.executable)
    archive_one(backend, "mem_dupe")

    first = backend.enqueue_erasure("mem_dupe")
    second = backend.enqueue_erasure("mem_dupe", scope="project", project_id="ignored")

    assert first["id"] == second["id"]
    assert second["status"] == "pending"
    assert second["scope"] == "global"  # the in-flight event wins
    assert len(list((tmp_path / "erasure").glob("*.json"))) == 1


# ---------------------------------------------------------------------------
# Forget / restore semantics through MemoryManager
# ---------------------------------------------------------------------------


def wire_memory(tmp_path, monkeypatch, bridge=None) -> tuple[MemoryManager, MemPalaceMemory]:
    backend = make_backend(tmp_path, python_executable=sys.executable)
    if bridge is not None:
        monkeypatch.setattr(backend, "_run_bridge_op", bridge)
    memory = MemoryManager(tmp_path / "data", vector_memory=backend)
    return memory, backend


def test_forget_enqueues_erasure_and_keeps_audit_chain(tmp_path, monkeypatch):
    calls = []
    memory, backend = wire_memory(tmp_path, monkeypatch, supported_bridge(calls))
    memory_id = add(memory, "擦除流程-THETA")

    forgotten = memory.set_memory_status(memory_id, status="forgotten", reason="用户要求")

    assert forgotten["status"] == "forgotten"
    assert backend.erasure_event(memory_id)["status"] == "pending"
    assert memory.recall("THETA") == []
    item = memory.list_memories(status="forgotten")["items"][0]
    assert item["sidecar_erasure"] == "erase_pending"

    assert backend.drain_erasure() == {"completed": 1, "failed": 0}
    assert [call[0] for call in calls] == ["capabilities", "erase"]
    erased = memory.list_memories(status="forgotten")["items"][0]
    assert erased["sidecar_erasure"] == "erased"
    assert memory.recall("THETA") == []

    events = (tmp_path / "data" / "memory_events.jsonl").read_text(
        encoding="utf-8"
    ).splitlines()
    assert [json.loads(line)["action"] for line in events] == ["forget"]
    assert (tmp_path / "data" / "conversations.jsonl").read_text(
        encoding="utf-8"
    ).count("\n") == 1


def test_restore_cancels_pending_erasure(tmp_path, monkeypatch):
    memory, backend = wire_memory(tmp_path, monkeypatch, supported_bridge([]))
    memory_id = add(memory, "可恢复-IOTA")
    memory.set_memory_status(memory_id, status="forgotten")

    restored = memory.set_memory_status(memory_id, status="active")

    assert restored["status"] == "active"
    assert backend.erasure_event(memory_id)["status"] == "cancelled"
    assert "IOTA" in memory.recall("IOTA")[0]["text"]
    assert restored["sidecar_erasure"] is None

    # Forgetting again starts a fresh erasure cycle.
    memory.set_memory_status(memory_id, status="forgotten")
    event = backend.erasure_event(memory_id)
    assert event["status"] == "pending"
    assert event["cycle"] == 2


def test_restore_after_erasure_succeeds_only_with_verified_reingest(
    tmp_path, monkeypatch
):
    memory, backend = wire_memory(tmp_path, monkeypatch, supported_bridge([]))
    memory_id = add(memory, "再 ingest-KAPPA")
    memory.set_memory_status(memory_id, status="forgotten")
    assert backend.drain_erasure() == {"completed": 1, "failed": 0}

    mined = []
    monkeypatch.setattr(backend, "_mine_event", lambda event: mined.append(event["id"]))
    restored = memory.set_memory_status(memory_id, status="active")

    assert restored["status"] == "active"
    assert mined, "re-ingest must run before unmasking"
    assert "KAPPA" in memory.recall("KAPPA")[0]["text"]


def test_restore_after_erasure_without_rebuild_is_refused(tmp_path, monkeypatch):
    memory, backend = wire_memory(tmp_path, monkeypatch, supported_bridge([]))
    memory_id = add(memory, "不可恢复-LAMBDA")
    memory.set_memory_status(memory_id, status="forgotten")
    assert backend.drain_erasure() == {"completed": 1, "failed": 0}
    for transcript in (tmp_path / "inbox").glob("*.md"):
        transcript.unlink()  # local verbatim source no longer rebuildable

    with pytest.raises(MemoryRestoreError) as raised:
        memory.set_memory_status(memory_id, status="active")

    assert raised.value.code == "sidecar_erased_unrecoverable"
    assert memory.get_memory(memory_id)["status"] == "forgotten"
    assert memory.recall("LAMBDA") == []


def test_sidecar_offline_defers_erasure_and_keeps_suppression(tmp_path, monkeypatch):
    monkeypatch.setattr(MemPalaceMemory, "is_available", staticmethod(lambda: False))
    backend = make_backend(tmp_path)  # no bridge interpreter, no embedded package
    memory = MemoryManager(tmp_path / "data", vector_memory=backend)
    memory_id = add(memory, "离线降级-MU")

    memory.set_memory_status(memory_id, status="forgotten")
    assert backend.drain_erasure() == {"completed": 0, "failed": 1}

    assert memory.recall("MU") == []
    item = memory.list_memories(status="forgotten")["items"][0]
    assert item["sidecar_erasure"] == "erase_failed"

    calls = []
    monkeypatch.setattr(backend, "_run_bridge_op", supported_bridge(calls))
    monkeypatch.setattr(MemPalaceMemory, "is_available", staticmethod(lambda: True))
    assert backend.drain_erasure() == {"completed": 1, "failed": 0}
    assert memory.list_memories(status="forgotten")["items"][0][
        "sidecar_erasure"
    ] == "erased"


# ---------------------------------------------------------------------------
# Cross-device portable scope mapping
# ---------------------------------------------------------------------------


def git_repo(path, monkeypatch, url: str):
    path.mkdir(parents=True, exist_ok=True)
    (path / ".git").mkdir(exist_ok=True)
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *_args, **_kwargs: subprocess.CompletedProcess([], 0, f"{url}\n", ""),
    )


def test_portable_scope_write_and_compatible_read(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    git_repo(repo, monkeypatch, "https://example.com/team/repo.git")
    store = ProjectIdentityStore(tmp_path / "identities.sqlite")
    memory = MemoryManager(tmp_path / "data", identity_store=store)

    memory_id = add(memory, "可移植-NU", repo)

    record = memory.get_memory(memory_id)
    portable = store.portable_key_for(repo)
    assert portable is not None
    assert record["project_id"] == portable
    assert record["path_project_id"] != portable

    path_namespace = f"project:{record['path_project_id']}"
    assert "NU" in memory.recall("NU", namespace=path_namespace)[0]["text"]
    assert "NU" in memory.recall("NU", namespace=f"project:{portable}")[0]["text"]

    # Legacy path-hash records stay readable through the same namespace.
    legacy = MemoryManager(tmp_path / "legacy")
    legacy_id = add(legacy, "旧路径哈希-XI", repo)
    legacy_record = legacy.get_memory(legacy_id)
    assert legacy_record["project_id"] == record["path_project_id"]
    (tmp_path / "data" / "conversations.jsonl").open("a", encoding="utf-8").write(
        (tmp_path / "legacy" / "conversations.jsonl").read_text(encoding="utf-8")
    )
    combined = "\n".join(
        item["text"] for item in memory.recall("哈希", limit=10, namespace=path_namespace)
    )
    assert "旧路径哈希-XI" in combined


def test_cross_device_mapping_requires_explicit_binding(tmp_path, monkeypatch):
    url = "https://example.com/team/shared-repo.git"
    repo_a = tmp_path / "device-a-checkout"
    git_repo(repo_a, monkeypatch, url)
    store_a = ProjectIdentityStore(tmp_path / "a.sqlite")
    memory_a = MemoryManager(tmp_path / "data_a", identity_store=store_a)
    source_record_id = add(memory_a, "跨设备-OMICRON", repo_a)
    portable = memory_a.get_memory(source_record_id)["project_id"]
    source_identity = store_a.get_or_create(repo_a)

    # Device B receives the synced record but no alias map and no binding.
    repo_b = tmp_path / "device-b-checkout"
    store_b = ProjectIdentityStore(tmp_path / "b.sqlite")
    (tmp_path / "data_b").mkdir()
    (tmp_path / "data_b" / "conversations.jsonl").write_text(
        (tmp_path / "data_a" / "conversations.jsonl").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    memory_b = MemoryManager(tmp_path / "data_b", identity_store=store_b)
    b_path_id = project_memory_scope({"project_path": str(repo_b)})["project_id"]

    assert memory_b.recall("OMICRON", namespace=f"project:{b_path_id}") == []

    git_repo(repo_b, monkeypatch, url)
    local_identity = store_b.get_or_create(repo_b)
    store_b.bind_external(
        source_host_id=store_a.host_id(),
        source_project_id=source_identity["project_id"],
        portable_key=portable,
        local_project_id=local_identity["project_id"],
    )
    rebound = MemoryManager(tmp_path / "data_b", identity_store=store_b)

    found = rebound.recall("OMICRON", namespace=f"project:{b_path_id}")
    assert found and "跨设备-OMICRON" in found[0]["text"]


def test_binding_refused_and_deletion_never_touches_memories(tmp_path, monkeypatch):
    url = "https://example.com/team/shared-repo.git"
    repo_a = tmp_path / "a"
    git_repo(repo_a, monkeypatch, url)
    store_a = ProjectIdentityStore(tmp_path / "a.sqlite")
    memory_a = MemoryManager(tmp_path / "data_a", identity_store=store_a)
    source_record_id = add(memory_a, "删除绑定-PI", repo_a)
    portable = memory_a.get_memory(source_record_id)["project_id"]
    source_identity = store_a.get_or_create(repo_a)

    repo_b = tmp_path / "b"
    git_repo(repo_b, monkeypatch, url)
    store_b = ProjectIdentityStore(tmp_path / "b.sqlite")
    local_identity = store_b.get_or_create(repo_b)

    # A mismatched portable key is refused before any mapping exists.
    with pytest.raises(ValueError, match="portable"):
        store_b.bind_external(
            source_host_id=store_a.host_id(),
            source_project_id=source_identity["project_id"],
            portable_key="git_" + "0" * 64,
            local_project_id=local_identity["project_id"],
        )

    (tmp_path / "data_b").mkdir()
    (tmp_path / "data_b" / "conversations.jsonl").write_text(
        (tmp_path / "data_a" / "conversations.jsonl").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    memory_b = MemoryManager(tmp_path / "data_b", identity_store=store_b)
    global_id = add(memory_b, "本机全局-RHO")
    own_id = add(memory_b, "本机项目-SIGMA", repo_b)
    store_b.bind_external(
        source_host_id=store_a.host_id(),
        source_project_id=source_identity["project_id"],
        portable_key=portable,
        local_project_id=local_identity["project_id"],
    )
    b_namespace = f"project:{project_memory_scope({'project_path': str(repo_b)})['project_id']}"
    bound = MemoryManager(tmp_path / "data_b", identity_store=store_b)
    assert "PI" in bound.recall("PI", namespace=b_namespace)[0]["text"]

    store_b.delete_binding(store_a.host_id(), source_identity["project_id"])
    unbound = MemoryManager(tmp_path / "data_b", identity_store=store_b)

    # The binding row is gone; nothing else is. B's own same-origin checkout
    # keeps its portable scope (local alias), and global memories are intact.
    assert store_b.bindings() == []
    assert "RHO" in unbound.recall("RHO")[0]["text"]
    assert "SIGMA" in unbound.recall("SIGMA", namespace=b_namespace)[0]["text"]
    records = (tmp_path / "data_b" / "conversations.jsonl").read_text(
        encoding="utf-8"
    ).splitlines()
    assert len(records) == 3  # nothing physically deleted with the binding
    catalog_ids = {
        item["memory_id"] for item in unbound.list_memories(status="all")["items"]
    }
    assert {source_record_id, global_id, own_id} <= catalog_ids

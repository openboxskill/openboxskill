"""Task 08: subagent DAG, sibling timeline, and cross-host relay acceptance."""

import asyncio
import threading
import time
from copy import deepcopy

import pytest
from fastapi.testclient import TestClient

from capabilities.manager import CapabilityManager
from config.settings import Settings
from core.goal_handoff import build_goal_handoff_bundle
from core.session_handoff import build_handoff_bundle
from core.subagent_handoff import (
    SubagentHandoffError,
    build_subagent_handoff_bundle,
    verify_subagent_handoff_bundle,
)
from core.subagents import SubagentStore
from web.app import create_app

AUTHORITY = {"allowed_agents": ["work_agent", "knowledge_agent"]}


def make_store(tmp_path, name="subagents.sqlite"):
    return SubagentStore(tmp_path / name)


def create_task(store, logical, thread="thread", run="run-1", **overrides):
    params = {
        "logical_task_id": logical,
        "thread_id": thread,
        "parent_run_id": run,
        "agent": "work_agent",
        "task_type": "coding",
        "request": f"完成 {logical}",
        "authority": AUTHORITY,
    }
    return store.create_task(**(params | overrides))


def test_dag_rejects_cycles_cross_parent_and_authority_escape(tmp_path):
    store = make_store(tmp_path)
    create_task(store, "a")
    create_task(store, "b", depends_on=["a"])
    create_task(store, "c", depends_on=["b"])

    with pytest.raises(ValueError, match="cycle"):
        store.revise_task("thread", "a", depends_on=["c"])
    with pytest.raises(ValueError, match="itself"):
        create_task(store, "self", depends_on=["self"])
    with pytest.raises(ValueError, match="Unknown"):
        create_task(store, "orphan", depends_on=["missing"])

    create_task(store, "foreign", thread="other-thread")
    with pytest.raises(PermissionError, match="parent context"):
        create_task(store, "spy", depends_on=["foreign"])
    with pytest.raises(PermissionError, match="authority"):
        create_task(store, "rogue", agent="creative_agent")
    store.close()


def test_ready_claim_blocked_and_crash_lease_recovery(tmp_path):
    store = make_store(tmp_path)
    upstream = create_task(store, "upstream")
    downstream = create_task(store, "downstream", depends_on=["upstream"])

    # A node with incomplete dependencies can never be claimed.
    assert store.get_task(downstream["task_id"])["status"] == "pending"
    assert store.claim_task(downstream["task_id"], owner="w1") is None

    # Exactly one concurrent claim wins.
    claimed = store.claim_task(upstream["task_id"], owner="w1", lease_seconds=60)
    assert claimed is not None and claimed["status"] == "claimed"
    results = []
    racers = [
        threading.Thread(
            target=lambda i=i: results.append(
                store.claim_task(upstream["task_id"], owner=f"w{i}") is not None
            )
        )
        for i in range(2, 6)
    ]
    for racer in racers:
        racer.start()
    for racer in racers:
        racer.join()
    assert results == [False, False, False, False]

    # Completing the dependency makes the downstream node ready.
    finished = store.complete_task(
        upstream["task_id"],
        owner="w1",
        output_evidence={"summary": "上游完成", "tests": "pass"},
    )
    assert finished["status"] == "complete"
    assert finished["result_preview"] == "上游完成"
    assert finished["evidence_hash"]
    # A verified recovery never completes the node twice.
    again = store.complete_task(upstream["task_id"], owner="w1")
    assert again["status"] == "complete"
    assert again["revision"] == finished["revision"]
    assert store.get_task(downstream["task_id"])["status"] == "ready"

    # A crashed claim returns to the pool exactly once after its lease expires.
    leased = store.claim_task(downstream["task_id"], owner="w1", lease_seconds=1)
    assert leased is not None
    time.sleep(1.05)
    assert store.recover_expired_leases("thread") == 1
    assert store.recover_expired_leases("thread") == 0
    reclaimed = store.claim_task(downstream["task_id"], owner="w2")
    assert reclaimed is not None and reclaimed["lease_owner"] == "w2"

    # A failed dependency blocks the downstream with an explicit reason.
    store.complete_task(downstream["task_id"], owner="w2", status="incomplete")
    child = create_task(store, "child", depends_on=["downstream"])
    blocked = store.get_task(child["task_id"])
    assert blocked["status"] == "blocked"
    assert blocked["blocked_reason"]["blocked_by"] == [
        {"logical_task_id": "downstream", "status": "incomplete"}
    ]
    assert store.claim_task(child["task_id"], owner="w1") is None
    store.close()


def test_same_logical_owner_can_resume_claim_without_stealing_lease(tmp_path):
    store = make_store(tmp_path)
    task = create_task(store, "resume")
    first = store.claim_task(task["task_id"], owner="run:child", lease_seconds=60)
    assert first is not None
    assert store.claim_task(task["task_id"], owner="other-run") is None

    resumed = store.claim_task(task["task_id"], owner="run:child", lease_seconds=120)

    assert resumed is not None
    assert resumed["lease_owner"] == "run:child"
    assert resumed["lease_expires_at"] >= first["lease_expires_at"]
    store.close()


def test_cross_turn_reuse_and_revision_invalidation_keep_evidence(tmp_path):
    store = make_store(tmp_path)
    first = create_task(store, "fetch", run="turn-1")
    second = create_task(store, "analyze", depends_on=["fetch"], run="turn-1")
    store.claim_task(first["task_id"], owner="w1")
    completed_first = store.complete_task(
        first["task_id"], owner="w1", output_evidence={"summary": "数据已抓取"}
    )
    store.claim_task(second["task_id"], owner="w1")
    store.complete_task(
        second["task_id"], owner="w1", output_evidence={"summary": "分析完成"}
    )

    # Turn 2 reuses the same stable nodes instead of completing them again.
    reused = create_task(store, "fetch", run="turn-2")
    assert reused["task_id"] == first["task_id"]
    assert reused["status"] == "complete"
    assert reused["revision"] == 1
    assert reused["parent_run_id"] == "turn-2"

    # A goal change revises the node and invalidates affected downstream work.
    revised = store.revise_task("thread", "fetch", request="抓取更全面的数据")
    assert revised["revision"] == 2
    assert revised["status"] == "ready"  # no dependencies, immediately schedulable
    assert revised["output_hash"] is None
    assert revised["evidence_log"][0]["output_hash"] == completed_first["evidence_hash"]
    downstream = store.get_task(second["task_id"])
    assert downstream["status"] == "pending"
    assert downstream["output_hash"] is None
    assert downstream["evidence_log"][0]["status"] == "complete"
    assert downstream["evidence_log"][0]["output_hash"]
    store.close()


def test_cross_turn_create_revises_changed_execution_meaning(tmp_path):
    store = make_store(tmp_path)
    authority = {"allowed_agents": ["work_agent", "knowledge_agent"]}
    first = store.create_task(
        logical_task_id="stable",
        thread_id="thread",
        parent_run_id="turn-1",
        agent="work_agent",
        task_type="coding",
        request="inspect",
        authority=authority,
    )
    dependent = store.create_task(
        logical_task_id="dependent",
        thread_id="thread",
        parent_run_id="turn-1",
        agent="work_agent",
        task_type="coding",
        request="apply",
        authority=authority,
        depends_on=["stable"],
    )
    store.claim_task(first["task_id"], owner="worker")
    store.complete_task(
        first["task_id"], owner="worker", output_evidence={"summary": "old"}
    )
    store.claim_task(dependent["task_id"], owner="worker")
    store.complete_task(
        dependent["task_id"], owner="worker", output_evidence={"summary": "old child"}
    )

    revised = store.create_task(
        logical_task_id="stable",
        thread_id="thread",
        parent_run_id="turn-2",
        agent="knowledge_agent",
        task_type="research",
        request="inspect",
        authority=authority,
    )

    assert revised["revision"] == 2
    assert revised["status"] == "ready"
    assert revised["parent_run_id"] == "turn-2"
    assert revised["agent"] == "knowledge_agent"
    assert revised["evidence_hash"] is None
    assert revised["evidence_log"][0]["status"] == "complete"
    invalidated = store.get_task(dependent["task_id"])
    assert invalidated["status"] == "pending"
    assert invalidated["evidence_hash"] is None
    assert invalidated["evidence_log"][0]["status"] == "complete"
    store.close()


def test_cancelling_one_node_blocks_only_its_dependents(tmp_path):
    store = make_store(tmp_path)
    create_task(store, "root")
    middle = create_task(store, "middle", depends_on=["root"])
    leaf = create_task(store, "leaf", depends_on=["middle"])
    create_task(store, "sibling", depends_on=["root"])
    create_task(store, "unrelated")

    store.cancel_task(middle["task_id"])
    leaf_now = store.get_task(leaf["task_id"])
    assert leaf_now["status"] == "blocked"
    assert leaf_now["blocked_reason"]["blocked_by"] == [
        {"logical_task_id": "middle", "status": "cancelled"}
    ]
    by_logical = {
        task["logical_task_id"]: task["status"] for task in store.list_tasks("thread")
    }
    assert by_logical["sibling"] == "pending"
    assert by_logical["unrelated"] == "ready"
    assert by_logical["root"] == "ready"
    store.close()


def test_timeline_is_fifo_bounded_and_thread_scoped(tmp_path):
    store = make_store(tmp_path)
    alpha = store.create(
        logical_id="alpha", thread_id="thread", parent_run_id="run",
        agent="work_agent", task_type="coding", request="甲", authority={},
    )
    beta = store.create(
        logical_id="beta", thread_id="thread", parent_run_id="run",
        agent="work_agent", task_type="coding", request="乙", authority={},
    )
    outsider = store.create(
        logical_id="outsider", thread_id="other", parent_run_id="run",
        agent="work_agent", task_type="coding", request="外部", authority={},
    )
    store.add_instruction(alpha["subagent_id"], "第一条指令")
    store.send_peer_message(alpha["subagent_id"], beta["subagent_id"], "长" * 500)
    store.add_message(
        beta["subagent_id"],
        direction="child_to_parent",
        kind="result",
        payload={"text": "乙的阶段性结果"},
    )
    store.add_message(
        outsider["subagent_id"],
        direction="parent_to_child",
        kind="request",
        payload={"text": "别的线程的消息"},
    )

    timeline = store.timeline("thread", preview_chars=40)
    assert [item["kind"] for item in timeline] == [
        "instruction", "peer_message", "result",
    ]
    assert timeline[0]["from"] == "parent" and timeline[0]["to"] == "alpha"
    assert timeline[1]["from"] == "alpha" and timeline[1]["to"] == "beta"
    assert timeline[1]["truncated"] is True
    assert len(timeline[1]["preview"]) == 40
    assert timeline[2]["from"] == "beta" and timeline[2]["to"] == "parent"
    assert timeline[2]["consumed_at"] is None
    assert all("别的线程" not in item["preview"] for item in timeline)

    consumed = store.consume_inbox(beta["subagent_id"])
    assert [item["kind"] for item in consumed] == ["peer_message"]
    after = store.timeline("thread")
    assert after[1]["consumed_at"] is not None

    mobile = store.timeline_mobile("thread")
    assert [item["kind"] for item in mobile] == [
        "instruction", "peer_message", "result",
    ]
    for entry in mobile:
        assert set(entry) == {
            "message_id", "kind", "from", "to", "created_at", "status",
        }
    assert mobile[1]["status"] == "consumed"
    assert mobile[2]["status"] == "pending"
    store.close()


def _goal_bundle():
    host_id = "host_" + "1" * 32
    session_bundle = build_handoff_bundle(
        {
            "thread_id": "source-task",
            "messages": [{"role": "user", "content": "继续"}],
            "metadata": {"title": "迁移", "collaboration_mode": "build"},
            "updated_at": "2026-08-12T00:00:00+00:00",
        },
        source_host_id=host_id,
        project_context={
            "project_id": "project_" + "2" * 32,
            "project_host_id": host_id,
            "portable_key": "git_" + "3" * 64,
            "relative_path": ".",
            "selected_files": [],
        },
    )
    return build_goal_handoff_bundle(
        session_bundle=session_bundle,
        goal={
            "goal_id": "goal_" + "4" * 32,
            "objective": "完成迁移",
            "success_criteria": ["测试通过"],
            "constraints": [],
            "status": "paused",
            "revision": 1,
            "auto_continue": True,
        },
        recent_evidence=[{"kind": "test", "status": "success", "passed": True}],
        recoverable_boundary=None,
    )


def _dag_tasks(tmp_path):
    store = make_store(tmp_path)
    done = create_task(store, "scan")
    waiting = create_task(store, "apply", depends_on=["scan"])
    store.claim_task(done["task_id"], owner="w1")
    store.complete_task(
        done["task_id"], owner="w1", output_evidence={"summary": "扫描完成"}
    )
    tasks = store.list_tasks("thread")
    store.close()
    assert store is not None and waiting is not None
    return tasks


def test_subagent_handoff_bundle_is_structural_and_verifiable(tmp_path):
    bundle = build_subagent_handoff_bundle(
        goal_bundle=_goal_bundle(), dag_tasks=_dag_tasks(tmp_path)
    )
    assert verify_subagent_handoff_bundle(bundle) == bundle
    nodes = {node["logical_task_id"]: node for node in bundle["subagent_dag"]["nodes"]}
    assert set(nodes) == {"scan", "apply"}
    assert nodes["scan"]["status"] == "complete"
    assert nodes["scan"]["result_preview"] == "扫描完成"
    assert nodes["scan"]["evidence_hash"]
    assert nodes["apply"]["depends_on"] == ["scan"]
    assert nodes["apply"]["result_preview"] is None
    for node in nodes.values():
        assert set(node) == {
            "logical_task_id", "agent", "task_type", "depends_on", "status",
            "revision", "result_preview", "evidence_hash",
        }
    serialized = str(bundle)
    for forbidden in (
        "checkpoint_json", "authority_json", "approval_id", "project_path", "C:\\",
    ):
        assert forbidden not in serialized
    assert bundle["goal_bundle"]["execution_boundary"]["kind"] == "semantic_restart"

    tampered = deepcopy(bundle)
    tampered["subagent_dag"]["nodes"][0]["checkpoint"] = {"phase": "verified"}
    with pytest.raises(SubagentHandoffError):
        verify_subagent_handoff_bundle(tampered)
    cycled = deepcopy(bundle)
    cycled["subagent_dag"]["nodes"][0]["depends_on"] = ["apply"]
    with pytest.raises(SubagentHandoffError):
        verify_subagent_handoff_bundle(cycled)


def test_handoff_import_is_paused_idempotent_and_never_overwrites(tmp_path):
    bundle = build_subagent_handoff_bundle(
        goal_bundle=_goal_bundle(), dag_tasks=_dag_tasks(tmp_path)
    )
    nodes = verify_subagent_handoff_bundle(bundle)["subagent_dag"]["nodes"]

    target = make_store(tmp_path, "target.sqlite")
    outcome = target.import_handoff_tasks(
        thread_id="local-thread", parent_run_id="handoff:test", nodes=nodes
    )
    assert sorted(outcome["imported"]) == ["apply", "scan"]
    by_logical = {
        task["logical_task_id"]: task for task in target.list_tasks("local-thread")
    }
    # Verified work survives as evidence; unfinished work waits for confirmation.
    assert by_logical["scan"]["status"] == "complete"
    assert by_logical["scan"]["evidence_hash"] == nodes[0]["evidence_hash"]
    assert by_logical["scan"]["origin"] == "handoff"
    assert by_logical["apply"]["status"] == "paused"

    repeat = target.import_handoff_tasks(
        thread_id="local-thread", parent_run_id="handoff:test", nodes=nodes
    )
    assert sorted(repeat["skipped"]) == ["apply", "scan"]
    assert repeat["imported"] == []

    changed = [dict(node, revision=9) if node["logical_task_id"] == "scan" else node
               for node in nodes]
    conflict = target.import_handoff_tasks(
        thread_id="local-thread", parent_run_id="handoff:test", nodes=changed
    )
    assert conflict["conflicts"] == ["scan"]
    kept = {
        task["logical_task_id"]: task for task in target.list_tasks("local-thread")
    }
    assert kept["scan"]["revision"] == 1

    # The user confirms, then pending work resumes; discards only drop pending work.
    assert target.resume_imported_tasks("local-thread") == 1
    resumed = {
        task["logical_task_id"]: task["status"]
        for task in target.list_tasks("local-thread")
    }
    assert resumed["apply"] == "ready"  # its dependency survived as complete
    create_task(target, "extra", thread="local-thread")
    assert target.discard_pending_tasks("local-thread") == 2
    remaining = {
        task["logical_task_id"]: task["status"]
        for task in target.list_tasks("local-thread")
    }
    assert remaining == {"scan": "complete"}
    target.close()


def make_client(tmp_path):
    settings = Settings(
        _env_file=None,
        llm_provider="local",
        memory_backend="local",
        bigbox_memory_dir=tmp_path / "data",
        goal_continuation_enabled=False,
    )
    skill_root = tmp_path / "skills"
    skill = skill_root / "demo"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        "---\nname: Demo\ndescription: Demo skill\n---\n",
        encoding="utf-8",
    )
    capabilities = CapabilityManager(
        tmp_path / "capabilities.json",
        skill_roots=[skill_root],
        plugin_roots=[],
        managed_plugin_root=tmp_path / "plugins",
    )
    return TestClient(
        create_app(
            settings,
            env_path=tmp_path / ".env",
            capability_manager=capabilities,
        )
    )


def test_dag_and_timeline_apis_expose_nodes_edges_and_safe_mobile_view(tmp_path):
    with make_client(tmp_path) as client:
        store = client.app.state.container.runtime.subagent_store
        parent = create_task(store, "root", thread="api-thread")
        create_task(store, "child", thread="api-thread", depends_on=["root"])
        store.cancel_task(parent["task_id"])
        child_agent = store.create(
            logical_id="c1", thread_id="api-thread", parent_run_id="run",
            agent="work_agent", task_type="coding", request="子任务", authority={},
        )
        store.add_instruction(child_agent["subagent_id"], "请开始")

        dag = client.get("/api/threads/api-thread/subagent-dag")
        timeline = client.get("/api/threads/api-thread/subagent-timeline")
        mobile = client.get(
            "/api/threads/api-thread/subagent-timeline", params={"view": "mobile"}
        )

    assert dag.status_code == 200
    payload = dag.json()
    assert payload["edges"] == [{"from": "root", "to": "child"}]
    statuses = {node["logical_task_id"]: node for node in payload["nodes"]}
    assert statuses["child"]["status"] == "blocked"
    assert statuses["child"]["blocked_reason"]["blocked_by"] == [
        {"logical_task_id": "root", "status": "cancelled"}
    ]
    assert payload["host_boundary"]["crosses_host_boundary"] is False
    assert timeline.status_code == 200
    assert timeline.json()["items"][0]["preview"] == "请开始"
    assert mobile.status_code == 200
    entry = mobile.json()["items"][0]
    assert set(entry) == {"message_id", "kind", "from", "to", "created_at", "status"}


def test_subagent_handoff_import_requires_binding_and_confirmation(tmp_path):
    bundle = build_subagent_handoff_bundle(
        goal_bundle=_goal_bundle(), dag_tasks=_dag_tasks(tmp_path)
    )
    with make_client(tmp_path) as client:
        unconfirmed = client.post(
            "/api/subagent-handoffs/import", json={"bundle": bundle}
        )
        # The foreign project identity has no explicit local binding.
        rejected = client.post(
            "/api/subagent-handoffs/import",
            json={"bundle": bundle, "confirmed": True},
        )
    assert unconfirmed.status_code == 409
    assert rejected.status_code == 409
    assert "explicit local binding" in str(rejected.json()["detail"])


def test_handoff_resume_endpoint_releases_paused_nodes_idempotently(tmp_path):
    with make_client(tmp_path) as client:
        store = client.app.state.container.runtime.subagent_store
        nodes = [
            {
                "logical_task_id": "done", "agent": "work_agent",
                "task_type": "coding", "depends_on": [], "status": "complete",
                "revision": 1, "result_preview": "已完成", "evidence_hash": "a" * 64,
            },
            {
                "logical_task_id": "held", "agent": "work_agent",
                "task_type": "coding", "depends_on": ["done"], "status": "pending",
                "revision": 1, "result_preview": None, "evidence_hash": None,
            },
        ]
        store.import_handoff_tasks(
            thread_id="relay", parent_run_id="handoff:t", nodes=nodes
        )
        unconfirmed = client.post("/api/threads/relay/subagent-handoff/resume")
        assert unconfirmed.status_code == 409
        assert store.get_task_by_logical("relay", "held")["status"] == "paused"

        confirmed = client.post(
            "/api/threads/relay/subagent-handoff/resume", params={"confirm": "true"}
        )
        assert confirmed.status_code == 200
        assert confirmed.json()["resumed"] == 1
        dag = confirmed.json()["dag"]
        statuses = {node["logical_task_id"]: node["status"] for node in dag["nodes"]}
        assert statuses == {"done": "complete", "held": "ready"}

        repeat = client.post(
            "/api/threads/relay/subagent-handoff/resume", params={"confirm": "true"}
        )
        assert repeat.status_code == 200
        assert repeat.json()["resumed"] == 0

        held_task = store.get_task_by_logical("relay", "held")
        claimed = store.claim_task(held_task["task_id"], owner="local-run")
        assert claimed is not None and claimed["status"] == "claimed"


def _agent_result(agent_name, role, request, task_type):
    return {
        "status": "success",
        "agent": agent_name,
        "role": role,
        "task_type": task_type,
        "mode": "local",
        "request": request,
        "run_id": "test",
        "memory_hits": 0,
        "tool_trace": [],
        "result": f"完成：{request}",
    }


def _dag_graph_runtime(tmp_path):
    from config.settings import Settings as _Settings
    from core.graph import build_graph

    return build_graph(
        _Settings(
            _env_file=None,
            llm_provider="local",
            bigbox_memory_dir=tmp_path / "data",
        )
    )


def _seed_dag_for_request(store, request, thread):
    from core.routing.orchestrator import decompose_independent_subtasks

    subtasks = decompose_independent_subtasks(request)
    assert len(subtasks) == 2
    authority = {"allowed_agents": sorted({item["agent"] for item in subtasks})}
    created = []
    for item in subtasks:
        created.append(
            store.create_task(
                logical_task_id=item["id"],
                thread_id=thread,
                parent_run_id="seed",
                agent=item["agent"],
                task_type=item["task_type"],
                request=item["request"],
                authority=authority,
            )
        )
    return subtasks, created, authority


def test_graph_does_not_start_dag_blocked_subtasks(monkeypatch, tmp_path):
    from core.agent import BaseAgent

    calls = []

    async def fake_arun(self, request, task_type, *args, **kwargs):
        calls.append(request)
        return _agent_result(self.name, self.role, request, task_type)

    monkeypatch.setattr(BaseAgent, "arun", fake_arun)
    runtime = _dag_graph_runtime(tmp_path)
    try:
        request = "写一篇产品文章，同时分析 Python 代码风险"
        subtasks, created, _authority = _seed_dag_for_request(
            runtime.subagent_store, request, "gated"
        )
        store = runtime.subagent_store
        store.revise_task(
            "gated", subtasks[1]["id"], depends_on=[subtasks[0]["id"]]
        )
        store.cancel_task(created[0]["task_id"])
        blocked = store.get_task_by_logical("gated", subtasks[1]["id"])
        assert blocked["status"] == "blocked"

        state = runtime.invoke(request, thread_id="gated", run_id="run")

        assert calls == []
        assert [item["status"] for item in state["subtasks"]] == [
            "incomplete", "incomplete",
        ]
        assert "已取消" in state["subtasks"][0]["verification"]["reason"]
        assert "阻塞" in state["subtasks"][1]["verification"]["reason"]
    finally:
        runtime.shutdown()


def test_graph_claims_ready_dag_node_and_writes_back_evidence(monkeypatch, tmp_path):
    from core.agent import BaseAgent

    calls = []

    async def fake_arun(self, request, task_type, *args, **kwargs):
        calls.append(request)
        return _agent_result(self.name, self.role, request, task_type)

    monkeypatch.setattr(BaseAgent, "arun", fake_arun)
    runtime = _dag_graph_runtime(tmp_path)
    try:
        request = "写一篇产品文章，同时分析 Python 代码风险"
        subtasks, _created, authority = _seed_dag_for_request(
            runtime.subagent_store, request, "wired"
        )
        store = runtime.subagent_store
        # The second subtask waits on a node outside this wave that never finishes.
        store.create_task(
            logical_task_id="external-prereq",
            thread_id="wired",
            parent_run_id="seed",
            agent=subtasks[0]["agent"],
            task_type=subtasks[0]["task_type"],
            request="波次外的前置任务",
            authority=authority,
        )
        store.revise_task(
            "wired", subtasks[1]["id"], depends_on=["external-prereq"]
        )

        state = runtime.invoke(request, thread_id="wired", run_id="run")

        assert calls == [subtasks[0]["request"]]
        assert state["subtasks"][0]["status"] == "complete"
        assert state["subtasks"][1]["status"] == "incomplete"
        assert "尚未完成" in state["subtasks"][1]["verification"]["reason"]

        first = store.get_task_by_logical("wired", subtasks[0]["id"])
        assert first["status"] == "complete"
        assert first["evidence_hash"]
        assert "完成" in (first["result_preview"] or "")
        assert first["lease_owner"] is None
        waiting = store.get_task_by_logical("wired", subtasks[1]["id"])
        assert waiting["status"] == "pending"
        assert waiting["lease_owner"] is None
    finally:
        runtime.shutdown()


def test_production_decomposition_creates_and_completes_durable_dag_nodes(
    monkeypatch, tmp_path
):
    from core.agent import BaseAgent
    from core.routing.orchestrator import decompose_independent_subtasks

    calls = []

    async def fake_arun(self, request, task_type, *args, **kwargs):
        calls.append(request)
        return _agent_result(self.name, self.role, request, task_type)

    monkeypatch.setattr(BaseAgent, "arun", fake_arun)
    runtime = _dag_graph_runtime(tmp_path)
    try:
        request = "写一篇产品文章，同时分析 Python 代码风险"
        expected = decompose_independent_subtasks(request)
        assert len(expected) == 2

        state = runtime.invoke(request, thread_id="automatic-dag", run_id="turn-1")

        nodes = runtime.subagent_store.list_tasks("automatic-dag")
        assert calls == [item["request"] for item in expected]
        assert [node["logical_task_id"] for node in nodes] == [
            item["id"] for item in expected
        ]
        assert [node["status"] for node in nodes] == ["complete", "complete"]
        assert all(node["evidence_hash"] for node in nodes)
        assert {node["parent_run_id"] for node in nodes} == {"turn-1"}
        assert [item["status"] for item in state["subtasks"]] == [
            "complete",
            "complete",
        ]

        # A new turn in the same task reuses the stable completed nodes and
        # retargets their parent run without repeating specialist side effects.
        runtime.invoke(request, thread_id="automatic-dag", run_id="turn-2")
        reused = runtime.subagent_store.list_tasks("automatic-dag")
        assert calls == [item["request"] for item in expected]
        assert {node["parent_run_id"] for node in reused} == {"turn-2"}
        assert [node["revision"] for node in reused] == [1, 1]
    finally:
        runtime.shutdown()


def test_graph_relays_dependent_subtask_within_same_wave(monkeypatch, tmp_path):
    from core.agent import BaseAgent

    events = []

    async def fake_arun(self, request, task_type, *args, **kwargs):
        events.append(("start", request))
        await asyncio.sleep(0.01)
        events.append(("end", request))
        return _agent_result(self.name, self.role, request, task_type)

    monkeypatch.setattr(BaseAgent, "arun", fake_arun)
    runtime = _dag_graph_runtime(tmp_path)
    try:
        request = "写一篇产品文章，同时分析 Python 代码风险"
        subtasks, _created, _authority = _seed_dag_for_request(
            runtime.subagent_store, request, "relay"
        )
        store = runtime.subagent_store
        store.revise_task(
            "relay", subtasks[1]["id"], depends_on=[subtasks[0]["id"]]
        )

        state = runtime.invoke(request, thread_id="relay", run_id="run")

        # B is claimed and executed in the same wave pass, strictly after A.
        assert events == [
            ("start", subtasks[0]["request"]),
            ("end", subtasks[0]["request"]),
            ("start", subtasks[1]["request"]),
            ("end", subtasks[1]["request"]),
        ]
        assert [item["status"] for item in state["subtasks"]] == [
            "complete", "complete",
        ]
        second = store.get_task_by_logical("relay", subtasks[1]["id"])
        assert second["status"] == "complete"
        assert second["evidence_hash"]
        assert second["lease_owner"] is None
    finally:
        runtime.shutdown()


def test_graph_relay_fills_freed_slots_without_widening_wave(monkeypatch, tmp_path):
    from core.agent import BaseAgent

    running = 0
    peak = 0
    events = []

    async def fake_arun(self, request, task_type, *args, **kwargs):
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        events.append(("start", request))
        await asyncio.sleep(0.02)
        events.append(("end", request))
        running -= 1
        return _agent_result(self.name, self.role, request, task_type)

    monkeypatch.setattr(BaseAgent, "arun", fake_arun)
    runtime = _dag_graph_runtime(tmp_path)
    try:
        from core.routing.orchestrator import decompose_independent_subtasks

        request = "写一篇产品文章；分析 Python 代码风险；整理项目知识库"
        subtasks = decompose_independent_subtasks(request)
        assert len(subtasks) == 3
        store = runtime.subagent_store
        authority = {"allowed_agents": sorted({item["agent"] for item in subtasks})}
        for item in subtasks:
            store.create_task(
                logical_task_id=item["id"],
                thread_id="slots",
                parent_run_id="seed",
                agent=item["agent"],
                task_type=item["task_type"],
                request=item["request"],
                authority=authority,
            )
        # The third subtask depends on the first; the second is independent.
        store.revise_task(
            "slots", subtasks[2]["id"], depends_on=[subtasks[0]["id"]]
        )

        state = runtime.invoke(request, thread_id="slots", run_id="run")

        assert [item["status"] for item in state["subtasks"]] == ["complete"] * 3
        # The relayed node starts only after its dependency freed a slot;
        # parallelism never exceeds the configured concurrency bound of 2.
        assert peak <= 2
        first_end = events.index(("end", subtasks[0]["request"]))
        third_start = events.index(("start", subtasks[2]["request"]))
        assert third_start > first_end
    finally:
        runtime.shutdown()


def test_graph_cancelled_upstream_does_not_relay_dependent(monkeypatch, tmp_path):
    from core.agent import BaseAgent

    calls = []
    runtime = _dag_graph_runtime(tmp_path)

    async def fake_arun(self, request, task_type, *args, **kwargs):
        calls.append(request)
        if request == upstream_request:
            # The upstream node is cancelled while its child is still running.
            runtime.subagent_store.cancel_task(upstream_task_id)
        return _agent_result(self.name, self.role, request, task_type)

    monkeypatch.setattr(BaseAgent, "arun", fake_arun)
    try:
        request = "写一篇产品文章，同时分析 Python 代码风险"
        subtasks, created, _authority = _seed_dag_for_request(
            runtime.subagent_store, request, "cancel"
        )
        store = runtime.subagent_store
        store.revise_task(
            "cancel", subtasks[1]["id"], depends_on=[subtasks[0]["id"]]
        )
        upstream_request = subtasks[0]["request"]
        upstream_task_id = created[0]["task_id"]

        state = runtime.invoke(request, thread_id="cancel", run_id="run")

        # The dependent never runs and stays blocked with an explicit reason.
        assert calls == [subtasks[0]["request"]]
        assert state["subtasks"][1]["status"] == "incomplete"
        assert "阻塞" in state["subtasks"][1]["verification"]["reason"]
        blocked = store.get_task_by_logical("cancel", subtasks[1]["id"])
        assert blocked["status"] == "blocked"
        assert blocked["blocked_reason"]["blocked_by"] == [
            {"logical_task_id": subtasks[0]["id"], "status": "cancelled"}
        ]
        assert store.claim_task(blocked["task_id"], owner="late") is None
    finally:
        runtime.shutdown()


def test_graph_never_relays_handoff_paused_nodes(monkeypatch, tmp_path):
    from core.agent import BaseAgent
    from core.routing.orchestrator import decompose_independent_subtasks

    calls = []

    async def fake_arun(self, request, task_type, *args, **kwargs):
        calls.append(request)
        return _agent_result(self.name, self.role, request, task_type)

    monkeypatch.setattr(BaseAgent, "arun", fake_arun)
    runtime = _dag_graph_runtime(tmp_path)
    try:
        request = "写一篇产品文章，同时分析 Python 代码风险"
        subtasks = decompose_independent_subtasks(request)
        assert len(subtasks) == 2
        store = runtime.subagent_store
        store.import_handoff_tasks(
            thread_id="held",
            parent_run_id="handoff:t",
            nodes=[
                {
                    "logical_task_id": subtasks[0]["id"],
                    "agent": subtasks[0]["agent"],
                    "task_type": subtasks[0]["task_type"],
                    "depends_on": [], "status": "complete", "revision": 1,
                    "result_preview": "异地已完成", "evidence_hash": "a" * 64,
                },
                {
                    "logical_task_id": subtasks[1]["id"],
                    "agent": subtasks[1]["agent"],
                    "task_type": subtasks[1]["task_type"],
                    "depends_on": [subtasks[0]["id"]], "status": "pending",
                    "revision": 1, "result_preview": None, "evidence_hash": None,
                },
            ],
        )

        state = runtime.invoke(request, thread_id="held", run_id="run")

        # Without explicit user confirmation the paused node is never relayed.
        assert calls == []
        assert state["subtasks"][1]["status"] == "incomplete"
        assert "确认" in state["subtasks"][1]["verification"]["reason"]
        held = store.get_task_by_logical("held", subtasks[1]["id"])
        assert held["status"] == "paused"
        assert held["lease_owner"] is None
    finally:
        runtime.shutdown()

import asyncio

import pytest

from core.subagent_control import SubagentControlRegistry
from core.subagents import SubagentStore


def test_subagent_lifecycle_messages_and_recovery(tmp_path):
    path = tmp_path / "subagents.sqlite"
    store = SubagentStore(path)
    child = store.create(
        logical_id="part-1",
        thread_id="thread-1",
        parent_run_id="run-1",
        agent="work_agent",
        task_type="work",
        request="完成独立修改",
        authority={"project_path": "/project", "approval_mode": "inherited"},
    )
    duplicate = store.create(
        logical_id="part-1",
        thread_id="thread-1",
        parent_run_id="run-1",
        agent="work_agent",
        task_type="work",
        request="完成独立修改",
        authority={"project_path": "/project", "approval_mode": "inherited"},
    )
    assert duplicate["subagent_id"] == child["subagent_id"]
    assert child["authority"]["approval_mode"] == "inherited"

    store.start(child["subagent_id"])
    store.add_message(
        child["subagent_id"],
        direction="parent_to_child",
        kind="request",
        payload={"text": "完成独立修改"},
    )
    finished = store.finish(
        child["subagent_id"],
        status="complete",
        result={"result": "done"},
        verification={"status": "complete"},
    )
    assert finished["status"] == "complete"
    assert store.messages(child["subagent_id"])[0]["payload"]["text"] == "完成独立修改"
    store.close()

    recovered = SubagentStore(path)
    assert recovered.list(thread_id="thread-1")[0]["result"]["result"] == "done"
    recovered.close()


def test_running_subagent_becomes_interrupted_after_restart(tmp_path):
    path = tmp_path / "subagents.sqlite"
    store = SubagentStore(path)
    child = store.create(
        logical_id="part-2",
        thread_id="thread-2",
        parent_run_id="run-2",
        agent="knowledge_agent",
        task_type="knowledge",
        request="查证资料",
        authority={},
    )
    store.start(child["subagent_id"])
    store.close()

    recovered = SubagentStore(path)
    assert recovered.get(child["subagent_id"])["status"] == "interrupted"
    recovered.close()


def test_subagent_pause_resume_cancel_and_instruction_consumption(tmp_path):
    store = SubagentStore(tmp_path / "subagents.sqlite")
    child = store.create(
        logical_id="controlled",
        thread_id="thread",
        parent_run_id="run",
        agent="work_agent",
        task_type="work",
        request="work",
        authority={},
    )
    store.start(child["subagent_id"])
    instruction = store.add_instruction(child["subagent_id"], "先运行安全检查")
    assert instruction["consumed_at"] is None
    consumed = store.consume_instructions(child["subagent_id"])
    assert consumed[0]["payload"]["text"] == "先运行安全检查"
    assert consumed[0]["consumed_at"]
    assert store.consume_instructions(child["subagent_id"]) == []

    assert store.request_pause(child["subagent_id"])["status"] == "pause_requested"
    assert store.acknowledge_pause(child["subagent_id"]) is True
    assert store.resume(child["subagent_id"])["status"] == "running"
    assert store.request_cancel(child["subagent_id"])["status"] == "cancelling"
    cancelled = store.finish_cancelled(child["subagent_id"])
    assert cancelled["status"] == "cancelled"
    assert cancelled["verification"]["status"] == "incomplete"
    with pytest.raises(RuntimeError, match="Cannot message"):
        store.add_instruction(child["subagent_id"], "too late")
    store.close()


def test_subagent_control_registry_pauses_resumes_and_cancels_one_task():
    async def exercise():
        controls = SubagentControlRegistry()
        registered = asyncio.Event()
        allow_boundary = asyncio.Event()
        reached_boundary = asyncio.Event()

        async def child():
            controls.register("child")
            registered.set()
            await allow_boundary.wait()
            reached_boundary.set()
            await controls.wait_until_resumed("child")
            await asyncio.Event().wait()

        task = asyncio.create_task(child())
        await registered.wait()
        assert controls.pause("child") is True
        allow_boundary.set()
        await reached_boundary.wait()
        await asyncio.sleep(0)
        assert task.done() is False
        assert controls.resume("child") is True
        await asyncio.sleep(0)
        assert controls.cancel("child") is True
        with pytest.raises(asyncio.CancelledError):
            await task
        controls.unregister("child")
        assert controls.contains("child") is False

    asyncio.run(exercise())


def test_erasing_thread_scrubs_child_content_but_keeps_lifecycle_shape(tmp_path):
    store = SubagentStore(tmp_path / "subagents.sqlite")
    child = store.create(
        logical_id="sensitive",
        thread_id="delete-thread",
        parent_run_id="run",
        agent="work_agent",
        task_type="work",
        request="sensitive request",
        authority={"project_path": "secret"},
    )
    store.add_message(
        child["subagent_id"],
        direction="parent_to_child",
        kind="request",
        payload={"text": "secret message"},
    )
    store.save_checkpoint(
        child["subagent_id"],
        {"phase": "verified", "directive_suffix": "secret checkpoint"},
    )

    assert store.erase_thread("delete-thread") == 1
    erased = store.get(child["subagent_id"])
    assert erased["request"] == "[deleted]"
    assert erased["authority"] == {}
    assert erased["result"] == {}
    assert erased["checkpoint"] == {}
    assert store.messages(child["subagent_id"])[0]["payload"] == {}
    store.close()


def test_dynamic_spawn_is_idempotent_bounded_and_inherits_authority(tmp_path):
    store = SubagentStore(tmp_path / "subagents.sqlite")
    authority = {"allowed_agents": ["work_agent"], "task_permissions": {"revision": 7}}
    first = store.spawn_dynamic(
        thread_id="thread", parent_run_id="parent", sender_subagent_id="sender",
        agent="work_agent", task_type="coding", request="实现独立模块",
        authority=authority, max_per_run=2,
    )
    duplicate = store.spawn_dynamic(
        thread_id="thread", parent_run_id="parent", sender_subagent_id="sender",
        agent="work_agent", task_type="coding", request="实现独立模块",
        authority=authority, max_per_run=2,
    )
    assert duplicate["subagent_id"] == first["subagent_id"]
    assert first["authority"] == authority
    assert first["spawn_kind"] == "dynamic"
    assert first["spawned_by"] == "sender"
    store.spawn_dynamic(
        thread_id="thread", parent_run_id="parent", sender_subagent_id="sender",
        agent="work_agent", task_type="coding", request="实现第二模块",
        authority=authority, max_per_run=2,
    )
    with pytest.raises(RuntimeError, match="limit"):
        store.spawn_dynamic(
            thread_id="thread", parent_run_id="parent", sender_subagent_id="sender",
            agent="work_agent", task_type="coding", request="实现第三模块",
            authority=authority, max_per_run=2,
        )
    with pytest.raises(PermissionError):
        store.spawn_dynamic(
            thread_id="thread", parent_run_id="other", sender_subagent_id="sender",
            agent="creative_agent", task_type="writing", request="越权",
            authority=authority, max_per_run=2,
        )


def test_peer_mailbox_is_fifo_and_rejects_cross_parent(tmp_path):
    store = SubagentStore(tmp_path / "subagents.sqlite")
    authority = {"allowed_agents": ["work_agent"]}
    sender = store.create(
        logical_id="sender", thread_id="thread", parent_run_id="parent",
        agent="work_agent", task_type="coding", request="send", authority=authority,
    )
    recipient = store.create(
        logical_id="recipient", thread_id="thread", parent_run_id="parent",
        agent="work_agent", task_type="coding", request="receive", authority=authority,
    )
    outsider = store.create(
        logical_id="outsider", thread_id="other", parent_run_id="other-parent",
        agent="work_agent", task_type="coding", request="other", authority=authority,
    )
    first = store.send_peer_message(sender["subagent_id"], recipient["subagent_id"], "第一条")
    second = store.send_peer_message(sender["subagent_id"], recipient["subagent_id"], "第二条")
    inbox = store.consume_inbox(recipient["subagent_id"])
    assert [item["message_id"] for item in inbox] == [first["message_id"], second["message_id"]]
    assert all(item["sender_subagent_id"] == sender["subagent_id"] for item in inbox)
    with pytest.raises(PermissionError):
        store.send_peer_message(sender["subagent_id"], outsider["subagent_id"], "越界")


def test_subagent_checkpoint_is_durable_and_revision_guarded(tmp_path):
    path = tmp_path / "subagents.sqlite"
    store = SubagentStore(path)
    child = store.create(
        logical_id="checkpoint", thread_id="thread", parent_run_id="parent",
        agent="work_agent", task_type="coding", request="work", authority={},
    )
    saved = store.save_checkpoint(child["subagent_id"], {"phase": "verified"})
    assert saved["checkpoint_revision"] == 1
    with pytest.raises(RuntimeError, match="revision conflict"):
        store.save_checkpoint(
            child["subagent_id"], {"phase": "wrong"}, expected_revision=0
        )
    store.close()
    reopened = SubagentStore(path)
    assert reopened.get(child["subagent_id"])["checkpoint"] == {"phase": "verified"}

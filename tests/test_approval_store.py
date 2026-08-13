"""Verify durable approvals retain lifecycle facts but never tool arguments."""

from __future__ import annotations

import sqlite3
import threading
import time

from core.approval import ApprovalBroker, ApprovalRequest
from core.safety.approval_store import ApprovalStore


def _request(*, approval_id: str = "approval-1") -> ApprovalRequest:
    now = time.time()
    return ApprovalRequest(
        approval_id=approval_id,
        run_id="run-1",
        thread_id="thread-1",
        tool_call_id="hashed-tool-call",
        tool_name="write_file",
        risk_level="write",
        summary="修改文件需要批准",
        arguments_preview={"path": "C:/private/secret.txt", "content": "TOKEN-123"},
        created_at=now,
        expires_at=now + 30,
    )


def test_store_excludes_argument_previews_and_recovers_orphans(tmp_path):
    path = tmp_path / "approvals.sqlite"
    store = ApprovalStore(path)
    store.record_pending(_request())
    store.close()

    raw = path.read_bytes()
    assert b"private" not in raw
    assert b"TOKEN-123" not in raw
    with sqlite3.connect(path) as connection:
        columns = {
            row[1] for row in connection.execute("PRAGMA table_info(approvals)").fetchall()
        }
    assert "arguments_preview" not in columns

    restarted = ApprovalStore(path)
    assert restarted.recover_orphaned() == 1
    record = restarted.get("approval-1")
    assert record is not None
    assert record.status == "interrupted"
    assert record.thread_id == "thread-1"
    restarted.close()


def test_broker_shutdown_marks_pending_interrupted_and_wakes_waiter(tmp_path):
    store = ApprovalStore(tmp_path / "approvals.sqlite")
    broker = ApprovalBroker(timeout_seconds=30, store=store)
    result: list[str] = []
    started = threading.Event()

    def wait_for_decision() -> None:
        result.append(
            broker.request(_request(), notify=lambda _event: started.set())
        )

    worker = threading.Thread(target=wait_for_decision)
    worker.start()
    assert started.wait(1)
    assert broker.shutdown() == 1
    worker.join(timeout=1)

    assert result == ["cancelled"]
    record = store.get("approval-1")
    assert record is not None
    assert record.status == "interrupted"
    store.close()


def test_resolved_approval_is_not_recoverable(tmp_path):
    store = ApprovalStore(tmp_path / "approvals.sqlite")
    broker = ApprovalBroker(timeout_seconds=1, store=store)

    decision = broker.request(
        _request(),
        notify=lambda event: broker.resolve(event["approval_id"], False),
    )

    assert decision == "denied"
    assert store.list_interrupted() == []
    assert store.get("approval-1").status == "denied"
    store.close()

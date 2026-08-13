import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from context.message_queue import MessageQueue, MessageQueueMutationBusy


def test_fifo_order():
    queue = MessageQueue()
    assert queue.begin_run_if_idle("thread-1") is True
    assert queue.begin_run_if_idle("thread-1") is False
    queue.enqueue("thread-1", {"message": "first"})
    queue.enqueue("thread-1", {"message": "second"})
    queue.enqueue("thread-1", {"message": "third"})

    assert queue.finish_run("thread-1")["message"] == "first"
    assert queue.finish_run("thread-1")["message"] == "second"
    assert queue.finish_run("thread-1")["message"] == "third"
    assert queue.finish_run("thread-1") is None
    assert queue.is_active("thread-1") is False


def test_restore_popped_message_releases_task_without_losing_fifo_order():
    queue = MessageQueue()
    queue.begin_run("thread-1")
    queue.enqueue("thread-1", {"message": "first"})
    queue.enqueue("thread-1", {"message": "second"})

    first = queue.finish_run("thread-1")
    assert first is not None
    queue.restore_and_release("thread-1", first)

    assert queue.is_active("thread-1") is False
    assert [item["message"] for item in queue.peek("thread-1")] == ["first", "second"]


def test_peek_does_not_consume_message():
    queue = MessageQueue()
    queue.enqueue("thread-1", {"message": "message"})

    assert queue.peek("thread-1")[0]["message"] == "message"
    assert queue.peek("thread-1")[0]["message"] == "message"
    assert queue.size("thread-1") == 1


def test_clear_removes_all_messages():
    queue = MessageQueue()
    queue.enqueue("thread-1", {"message": "one"})
    queue.enqueue("thread-1", {"message": "two"})

    assert queue.clear("thread-1") == 2

    assert queue.size("thread-1") == 0
    assert queue.peek("thread-1") == []


def test_size_tracks_queue_length():
    queue = MessageQueue()

    assert queue.size("thread-1") == 0
    queue.enqueue("thread-1", {"message": "a"})
    queue.enqueue("thread-1", {"message": "b"})
    assert queue.size("thread-1") == 2
    assert queue.size("thread-2") == 0


def test_concurrent_enqueue():
    queue = MessageQueue()
    message_count = 1_000

    with ThreadPoolExecutor(max_workers=10) as executor:
        list(
            executor.map(
                lambda index: queue.enqueue("thread-1", {"index": index}),
                range(message_count),
            )
        )

    assert queue.size("thread-1") == message_count
    assert {item["index"] for item in queue.peek("thread-1")} == set(range(message_count))


def test_threads_are_isolated_and_enqueue_adds_timestamp():
    queue = MessageQueue()

    first_position = queue.enqueue("thread-1", {"message": "one"})
    queue.enqueue("thread-2", {"message": "two"})

    assert first_position == 1
    assert queue.peek("thread-1")[0]["queued_at"]
    assert [item["message"] for item in queue.peek("thread-2")] == ["two"]


def test_metadata_mutation_is_atomic_against_active_or_queued_run():
    queue = MessageQueue()
    changes = []

    def mutate_idle():
        changes.append("idle")
        return "changed"

    assert queue.mutate_if_idle("idle", mutate_idle) == "changed"
    assert changes == ["idle"]
    queue.begin_run("active")
    assert queue.mutate_if_idle("active", lambda: changes.append("active")) is None
    queue.enqueue("queued", {"message": "later"})
    assert queue.mutate_if_idle("queued", lambda: changes.append("queued")) is None
    assert changes == ["idle"]


def test_mutation_claim_excludes_runs_queues_and_other_mutations():
    queue = MessageQueue()

    assert queue.begin_mutation_if_idle("thread") is True
    assert queue.is_mutating("thread") is True
    assert queue.begin_run_if_idle("thread") is False
    with pytest.raises(MessageQueueMutationBusy):
        queue.begin_run("thread")
    with pytest.raises(MessageQueueMutationBusy):
        queue.enqueue("thread", {"message": "later"})
    assert queue.mutate_if_idle("thread", lambda: "changed") is None
    assert queue.begin_mutation_if_idle("thread") is False

    queue.end_mutation("thread")
    assert queue.is_mutating("thread") is False
    assert queue.begin_run_if_idle("thread") is True

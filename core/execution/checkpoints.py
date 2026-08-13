"""Async SQLite lifecycle and run metadata for LangGraph checkpoints."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import aiosqlite
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver


class CheckpointRuntime:
    """Own one hardened AsyncSqliteSaver and its run-level status index."""

    def __init__(self, path: str | Path, *, enabled: bool = True) -> None:
        self.path = Path(path)
        self.enabled = enabled
        self._connection: aiosqlite.Connection | None = None
        self._saver: AsyncSqliteSaver | None = None
        self._closed = False
        self._started = False
        self._start_lock: asyncio.Lock | None = None

    @property
    def saver(self) -> AsyncSqliteSaver | None:
        """Return the saver after start; callers may compile lazily with `None`."""
        return self._saver

    async def start(self) -> AsyncSqliteSaver | None:
        """Open the database once and create checkpoint/status tables."""
        if not self.enabled:
            return None
        if self._closed:
            raise RuntimeError("CheckpointRuntime is already closed")
        if self._started:
            return self._saver
        if self._start_lock is None:
            self._start_lock = asyncio.Lock()
        async with self._start_lock:
            if self._started:
                return self._saver
            self.path.parent.mkdir(parents=True, exist_ok=True)
            connection = await aiosqlite.connect(str(self.path))
            saver = AsyncSqliteSaver(
                connection,
                serde=JsonPlusSerializer(
                    pickle_fallback=False,
                    allowed_msgpack_modules=None,
                ),
            )
            await saver.setup()
            await connection.execute(
                """
                CREATE TABLE IF NOT EXISTS bigbox_runs (
                    checkpoint_thread_id TEXT PRIMARY KEY,
                    conversation_thread_id TEXT NOT NULL,
                    run_id TEXT NOT NULL UNIQUE,
                    status TEXT NOT NULL,
                    last_node TEXT,
                    updated_at TEXT NOT NULL
                )
                """
            )
            now = datetime.now(UTC).isoformat()
            await connection.execute(
                """
                UPDATE bigbox_runs
                SET status = CASE
                    WHEN EXISTS (
                        SELECT 1 FROM checkpoints
                        WHERE checkpoints.thread_id = bigbox_runs.checkpoint_thread_id
                    ) THEN 'recoverable'
                    ELSE 'failed'
                END,
                updated_at = ?
                WHERE status = 'running'
                """,
                (now,),
            )
            await connection.commit()
            self._connection = connection
            self._saver = saver
            self._started = True
            return saver

    async def record_run(
        self,
        *,
        checkpoint_thread_id: str,
        conversation_thread_id: str,
        run_id: str,
        status: str,
        last_node: str | None = None,
    ) -> None:
        """Upsert privacy-safe run status without serializing runtime objects."""
        connection = self._connection
        if not self.enabled:
            return
        if connection is None:
            await self.start()
            connection = self._connection
        assert connection is not None
        await connection.execute(
            """
            INSERT INTO bigbox_runs (
                checkpoint_thread_id, conversation_thread_id, run_id,
                status, last_node, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(checkpoint_thread_id) DO UPDATE SET
                status = excluded.status,
                last_node = COALESCE(excluded.last_node, bigbox_runs.last_node),
                updated_at = excluded.updated_at
            """,
            (
                checkpoint_thread_id,
                conversation_thread_id,
                run_id,
                status,
                last_node,
                datetime.now(UTC).isoformat(),
            ),
        )
        await connection.commit()

    async def get_status(self, checkpoint_thread_id: str) -> dict[str, Any] | None:
        """Return one run status by its checkpoint-scoped thread ID."""
        if not self.enabled:
            return None
        await self.start()
        assert self._connection is not None
        cursor = await self._connection.execute(
            """
            SELECT run_id, status, last_node, updated_at
            FROM bigbox_runs WHERE checkpoint_thread_id = ?
            """,
            (checkpoint_thread_id,),
        )
        row = await cursor.fetchone()
        await cursor.close()
        if row is None:
            return None
        return {
            "run_id": row[0],
            "status": row[1],
            "checkpoint_thread_id": checkpoint_thread_id,
            "last_node": row[2],
            "updated_at": row[3],
        }

    async def get_status_by_run_id(self, run_id: str) -> dict[str, Any] | None:
        """Return one run status using the public run ID."""
        if not self.enabled:
            return None
        await self.start()
        assert self._connection is not None
        cursor = await self._connection.execute(
            "SELECT checkpoint_thread_id FROM bigbox_runs WHERE run_id = ?",
            (run_id,),
        )
        row = await cursor.fetchone()
        await cursor.close()
        return await self.get_status(row[0]) if row else None

    async def conversation_has_open_run(self, conversation_thread_id: str) -> bool:
        """Whether a task has a running or recoverable checkpointed run."""
        if not self.enabled:
            return False
        await self.start()
        assert self._connection is not None
        cursor = await self._connection.execute(
            "SELECT 1 FROM bigbox_runs "
            "WHERE conversation_thread_id = ? AND status IN ('running', 'recoverable') "
            "LIMIT 1",
            (conversation_thread_id,),
        )
        row = await cursor.fetchone()
        await cursor.close()
        return row is not None

    async def latest_open_run(self, conversation_thread_id: str) -> dict[str, Any] | None:
        """Return path-free metadata for the newest running/recoverable boundary."""
        if not self.enabled:
            return None
        await self.start()
        assert self._connection is not None
        cursor = await self._connection.execute(
            "SELECT status, last_node, updated_at FROM bigbox_runs "
            "WHERE conversation_thread_id = ? "
            "AND status IN ('running', 'recoverable') "
            "ORDER BY updated_at DESC LIMIT 1",
            (conversation_thread_id,),
        )
        row = await cursor.fetchone()
        await cursor.close()
        if row is None:
            return None
        return {"status": row[0], "last_node": row[1], "updated_at": row[2]}

    async def has_checkpoint(self, checkpoint_thread_id: str) -> bool:
        """Whether at least one durable node-boundary checkpoint exists."""
        saver = await self.start()
        if saver is None:
            return False
        config = {"configurable": {"thread_id": checkpoint_thread_id}}
        return await saver.aget_tuple(config) is not None

    async def latest_node(self, checkpoint_thread_id: str) -> str | None:
        """Return the node recorded by the newest checkpoint metadata."""
        saver = await self.start()
        if saver is None:
            return None
        config = {"configurable": {"thread_id": checkpoint_thread_id}}
        async for item in saver.alist(config, limit=20):
            writes = item.metadata.get("writes")
            if isinstance(writes, dict) and writes:
                return str(next(iter(writes)))
            values = item.checkpoint.get("channel_values", {})
            pending = [
                key.removeprefix("branch:to:")
                for key in values
                if isinstance(key, str) and key.startswith("branch:to:")
            ]
            if pending:
                next_node = pending[0]
                if next_node == "verifier":
                    selected = values.get("selected_agent")
                    return str(selected) if selected else "specialist"
                return {
                    "manager": "start",
                    "router": "manager",
                    "planner": "router",
                    "final_response": "verifier",
                    "finalize": "final_response",
                }.get(next_node, "planner")
        return None

    async def prune(self, keep_days: int, keep_per_conversation: int) -> int:
        """Delete expired and excess runs together with their graph records."""
        if not self.enabled:
            return 0
        await self.start()
        assert self._connection is not None
        cutoff = (datetime.now(UTC) - timedelta(days=keep_days)).isoformat()
        cursor = await self._connection.execute(
            """
            WITH ranked AS (
                SELECT checkpoint_thread_id, updated_at,
                       ROW_NUMBER() OVER (
                           PARTITION BY conversation_thread_id
                           ORDER BY updated_at DESC
                       ) AS rank
                FROM bigbox_runs
            )
            SELECT checkpoint_thread_id FROM ranked
            WHERE updated_at < ? OR rank > ?
            """,
            (cutoff, keep_per_conversation),
        )
        targets = [row[0] for row in await cursor.fetchall()]
        await cursor.close()
        for checkpoint_thread_id in targets:
            await self._connection.execute(
                "DELETE FROM writes WHERE thread_id = ?",
                (checkpoint_thread_id,),
            )
            await self._connection.execute(
                "DELETE FROM checkpoints WHERE thread_id = ?",
                (checkpoint_thread_id,),
            )
            await self._connection.execute(
                "DELETE FROM bigbox_runs WHERE checkpoint_thread_id = ?",
                (checkpoint_thread_id,),
            )
        await self._connection.commit()
        return len(targets)

    async def erase_conversation(self, conversation_thread_id: str) -> int:
        """Remove all resumable graph state belonging to a deleted task."""
        if not self.enabled:
            return 0
        await self.start()
        assert self._connection is not None
        cursor = await self._connection.execute(
            "SELECT checkpoint_thread_id FROM bigbox_runs "
            "WHERE conversation_thread_id = ?",
            (conversation_thread_id,),
        )
        targets = [row[0] for row in await cursor.fetchall()]
        await cursor.close()
        for checkpoint_thread_id in targets:
            await self._connection.execute(
                "DELETE FROM writes WHERE thread_id = ?",
                (checkpoint_thread_id,),
            )
            await self._connection.execute(
                "DELETE FROM checkpoints WHERE thread_id = ?",
                (checkpoint_thread_id,),
            )
        await self._connection.execute(
            "DELETE FROM bigbox_runs WHERE conversation_thread_id = ?",
            (conversation_thread_id,),
        )
        await self._connection.commit()
        return len(targets)

    async def shutdown(self) -> None:
        """Close SQLite deterministically so reset/restart can reopen the file."""
        connection = self._connection
        self._connection = None
        self._saver = None
        self._closed = True
        self._started = False
        if connection is not None:
            await connection.close()

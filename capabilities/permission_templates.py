"""Durable reusable task-permission overlays."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4


class PermissionTemplateStore:
    """Small SQLite catalog; templates are copied, never linked to tasks."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS permission_templates (
                    template_id TEXT PRIMARY KEY,
                    name TEXT NOT NULL COLLATE NOCASE UNIQUE,
                    policy_json TEXT NOT NULL,
                    revision TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )

    def list(self) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM permission_templates ORDER BY name COLLATE NOCASE"
            ).fetchall()
        return [self._public(row) for row in rows]

    def get(self, template_id: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM permission_templates WHERE template_id = ?",
                (template_id,),
            ).fetchone()
        return self._public(row) if row is not None else None

    def create(self, name: str, policy: dict[str, Any]) -> dict[str, Any]:
        normalized_name = self._name(name)
        now = datetime.now(UTC).isoformat()
        template_id = uuid4().hex
        try:
            with self._connect() as connection:
                connection.execute(
                    "INSERT INTO permission_templates VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        template_id,
                        normalized_name,
                        json.dumps(policy, ensure_ascii=False, sort_keys=True),
                        policy["revision"],
                        now,
                        now,
                    ),
                )
        except sqlite3.IntegrityError as exc:
            raise ValueError("Permission template name already exists") from exc
        return self.get(template_id) or {}

    def update(
        self,
        template_id: str,
        name: str,
        policy: dict[str, Any],
    ) -> dict[str, Any] | None:
        normalized_name = self._name(name)
        try:
            with self._connect() as connection:
                cursor = connection.execute(
                    """
                    UPDATE permission_templates
                    SET name = ?, policy_json = ?, revision = ?, updated_at = ?
                    WHERE template_id = ?
                    """,
                    (
                        normalized_name,
                        json.dumps(policy, ensure_ascii=False, sort_keys=True),
                        policy["revision"],
                        datetime.now(UTC).isoformat(),
                        template_id,
                    ),
                )
        except sqlite3.IntegrityError as exc:
            raise ValueError("Permission template name already exists") from exc
        return self.get(template_id) if cursor.rowcount else None

    def delete(self, template_id: str) -> bool:
        with self._connect() as connection:
            cursor = connection.execute(
                "DELETE FROM permission_templates WHERE template_id = ?",
                (template_id,),
            )
        return cursor.rowcount == 1

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path)
        connection.row_factory = sqlite3.Row
        return connection

    @staticmethod
    def _name(value: str) -> str:
        name = str(value).strip()
        if not 1 <= len(name) <= 80:
            raise ValueError("Permission template name must contain 1 to 80 characters")
        return name

    @staticmethod
    def _public(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "template_id": row["template_id"],
            "name": row["name"],
            "policy": json.loads(row["policy_json"]),
            "revision": row["revision"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

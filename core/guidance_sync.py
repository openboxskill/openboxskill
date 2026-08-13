"""Versioned cross-host AGENTS rule exchange bundles and merge state.

A bundle carries only portable identities, content hashes, and one bounded
rule body. It can never write files: every local write is re-submitted as an
ordinary ProjectGuidanceEditor preview/apply cycle so preview tokens,
expected_sha256 baselines, Plan/Build mode, task locks, permission guards,
and atomic replacement all stay in force.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import re
import sqlite3
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from threading import Lock
from typing import Any
from uuid import uuid4

from core.project_guidance import GUIDANCE_NAMES
from core.project_guidance_editor import ProjectGuidanceEditor
from core.project_identities import ProjectIdentityStore
from core.project_profiles import ProjectProfileStore

SCHEMA_VERSION = 1
MAX_CONTENT_BYTES = 32_768
MAX_BUNDLE_BYTES = 100_000
_HOST_ID = re.compile(r"^host_[0-9a-f]{32}$")
_PROJECT_ID = re.compile(r"^project_[0-9a-f]{32}$")
_PORTABLE_KEY = re.compile(r"^git_[0-9a-f]{64}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_OPCODE_KIND = {"replace": "modify", "delete": "delete", "insert": "insert"}


class GuidanceSyncError(ValueError):
    """The bundle, binding, or merge state is unsafe or malformed."""


class GuidanceSyncBindingRequired(GuidanceSyncError):
    """The external project identity has no explicit local binding."""

    def __init__(self, portable_key: str, candidates: list[str]) -> None:
        super().__init__(
            "External project identity requires an explicit local binding"
        )
        self.portable_key = portable_key
        self.candidates = candidates


class GuidanceSyncConflictError(GuidanceSyncError):
    """The local rule changed since the import baseline was recorded."""


def _canonical(value: dict[str, Any]) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def _now() -> str:
    return datetime.now(UTC).isoformat()


def normalize_rule_text(content: str) -> str:
    """Editor-compatible CRLF/LF and whitespace normalization before hashing."""
    normalized = content.replace("\r\n", "\n").replace("\r", "\n").strip()
    return f"{normalized}\n" if normalized else ""


def rule_sha256(content: str | None) -> str | None:
    """Hash exactly what the editor would have written for this text."""
    if content is None:
        return None
    normalized = normalize_rule_text(content)
    if not normalized:
        return None
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _normalize_relative(value: Any) -> tuple[str, str]:
    """Return (posix directory, canonical filename) for a rule path."""
    text = str(value or "").replace("\\", "/").strip()
    path = PurePosixPath(text)
    if not text or path.is_absolute() or ".." in path.parts or ":" in text:
        raise GuidanceSyncError("Guidance bundle rule path is invalid")
    canonical = next(
        (name for name in GUIDANCE_NAMES if name.casefold() == path.name.casefold()),
        None,
    )
    if canonical is None:
        raise GuidanceSyncError("Guidance bundle rule filename is not editable")
    directory = path.parent.as_posix()
    return ("." if directory in {"", "."} else directory, canonical)


def _sha(value: str | None, field: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not _SHA256.fullmatch(value):
        raise GuidanceSyncError(f"Guidance bundle {field} is invalid")
    return value


def build_guidance_bundle(
    *,
    source_host_id: str,
    source_project_id: str,
    portable_key: str,
    relative_path: str,
    base_sha256: str | None,
    local_sha256: str | None,
    content: str,
    created_at: str | None = None,
) -> dict[str, Any]:
    """Create a path-free, integrity-checked rule exchange bundle."""
    if not _HOST_ID.fullmatch(source_host_id):
        raise GuidanceSyncError("Guidance bundle source host identity is invalid")
    if not _PROJECT_ID.fullmatch(source_project_id):
        raise GuidanceSyncError("Guidance bundle source project identity is invalid")
    if not _PORTABLE_KEY.fullmatch(portable_key):
        raise GuidanceSyncError("Guidance bundle portable project identity is invalid")
    directory, filename = _normalize_relative(relative_path)
    normalized = normalize_rule_text(content)
    if not normalized:
        raise GuidanceSyncError("Guidance bundle rule content cannot be empty")
    if len(normalized.encode("utf-8")) > MAX_CONTENT_BYTES:
        raise GuidanceSyncError("Guidance bundle rule content exceeds the size limit")
    remote_sha256 = hashlib.sha256(normalized.encode("utf-8")).hexdigest()
    timestamp = str(created_at or _now())[:64]
    snapshot = {
        "source_host_id": source_host_id,
        "created_at": timestamp,
        "project": {
            "host_id": source_host_id,
            "project_id": source_project_id,
            "portable_key": portable_key,
            "relative_path": (
                filename if directory == "." else f"{directory}/{filename}"
            ),
        },
        "base_sha256": _sha(base_sha256, "base_sha256"),
        "local_sha256": _sha(local_sha256, "local_sha256"),
        "remote_sha256": remote_sha256,
        "content": normalized,
    }
    revision = hashlib.sha256(_canonical(snapshot)).hexdigest()
    transfer_id = "guidance_sync_" + hashlib.sha256(
        f"{source_host_id}\0{source_project_id}\0"
        f"{snapshot['project']['relative_path']}\0{revision}".encode()
    ).hexdigest()
    unsigned = {
        "schema_version": SCHEMA_VERSION,
        "transfer_id": transfer_id,
        "source_revision": revision,
        **snapshot,
    }
    bundle = {
        **unsigned,
        "integrity_sha256": hashlib.sha256(_canonical(unsigned)).hexdigest(),
    }
    if len(_canonical(bundle)) > MAX_BUNDLE_BYTES:
        raise GuidanceSyncError("Guidance sync bundle is too large")
    return bundle


def verify_guidance_bundle(value: Any) -> dict[str, Any]:
    """Validate schema, integrity, identities, hashes, and the bounded body."""
    if not isinstance(value, dict):
        raise GuidanceSyncError("Guidance sync bundle is invalid")
    try:
        encoded = _canonical(value)
    except (TypeError, ValueError) as exc:
        raise GuidanceSyncError("Guidance sync bundle is invalid") from exc
    if len(encoded) > MAX_BUNDLE_BYTES:
        raise GuidanceSyncError("Guidance sync bundle is too large")
    if set(value) != {
        "schema_version",
        "transfer_id",
        "source_revision",
        "source_host_id",
        "created_at",
        "project",
        "base_sha256",
        "local_sha256",
        "remote_sha256",
        "content",
        "integrity_sha256",
    } or value.get("schema_version") != SCHEMA_VERSION:
        raise GuidanceSyncError("Unsupported guidance sync bundle schema")
    integrity = value.get("integrity_sha256")
    unsigned = {key: item for key, item in value.items() if key != "integrity_sha256"}
    if (
        not isinstance(integrity, str)
        or not _SHA256.fullmatch(integrity)
        or hashlib.sha256(_canonical(unsigned)).hexdigest() != integrity
    ):
        raise GuidanceSyncError("Guidance sync bundle integrity check failed")
    source_host_id = value.get("source_host_id")
    created_at = value.get("created_at")
    if (
        not isinstance(source_host_id, str)
        or not _HOST_ID.fullmatch(source_host_id)
        or not isinstance(created_at, str)
        or not created_at.strip()
        or len(created_at) > 64
    ):
        raise GuidanceSyncError("Guidance sync bundle source identity is invalid")
    project = value.get("project")
    if not isinstance(project, dict) or set(project) != {
        "host_id",
        "project_id",
        "portable_key",
        "relative_path",
    }:
        raise GuidanceSyncError("Guidance sync bundle project identity is invalid")
    if (
        project.get("host_id") != source_host_id
        or not isinstance(project.get("project_id"), str)
        or not _PROJECT_ID.fullmatch(str(project.get("project_id")))
        or not isinstance(project.get("portable_key"), str)
        or not _PORTABLE_KEY.fullmatch(str(project.get("portable_key")))
    ):
        raise GuidanceSyncError("Guidance sync bundle project identity is invalid")
    directory, filename = _normalize_relative(project.get("relative_path"))
    project["relative_path"] = (
        filename if directory == "." else f"{directory}/{filename}"
    )
    content = value.get("content")
    if not isinstance(content, str):
        raise GuidanceSyncError("Guidance sync bundle content is invalid")
    normalized = normalize_rule_text(content)
    if not normalized or len(normalized.encode("utf-8")) > MAX_CONTENT_BYTES:
        raise GuidanceSyncError("Guidance sync bundle content is invalid")
    value["content"] = normalized
    remote = _sha(value.get("remote_sha256"), "remote_sha256")
    if remote != hashlib.sha256(normalized.encode("utf-8")).hexdigest():
        raise GuidanceSyncError("Guidance sync bundle content hash mismatch")
    base = _sha(value.get("base_sha256"), "base_sha256")
    local = _sha(value.get("local_sha256"), "local_sha256")
    snapshot = {
        "source_host_id": source_host_id,
        "created_at": created_at,
        "project": project,
        "base_sha256": base,
        "local_sha256": local,
        "remote_sha256": remote,
        "content": normalized,
    }
    revision = value.get("source_revision")
    if (
        not isinstance(revision, str)
        or not _SHA256.fullmatch(revision)
        or hashlib.sha256(_canonical(snapshot)).hexdigest() != revision
    ):
        raise GuidanceSyncError("Guidance sync bundle source revision is invalid")
    expected_transfer = "guidance_sync_" + hashlib.sha256(
        f"{source_host_id}\0{project['project_id']}\0"
        f"{project['relative_path']}\0{revision}".encode()
    ).hexdigest()
    if value.get("transfer_id") != expected_transfer:
        raise GuidanceSyncError("Guidance sync bundle transfer identity is invalid")
    return value


def _conflict_blocks(
    ours: str, theirs: str, filename: str
) -> tuple[list[dict[str, Any]], str]:
    """Structured ours/theirs line blocks plus a unified diff; never picks a side."""
    ours_lines = normalize_rule_text(ours).splitlines()
    theirs_lines = normalize_rule_text(theirs).splitlines()
    blocks: list[dict[str, Any]] = []
    matcher = difflib.SequenceMatcher(None, ours_lines, theirs_lines)
    for tag, ours_start, ours_end, theirs_start, theirs_end in matcher.get_opcodes():
        if tag == "equal":
            continue
        blocks.append(
            {
                "index": len(blocks),
                "kind": _OPCODE_KIND[tag],
                "base_lines": None,
                "ours_range": [ours_start + 1, ours_end],
                "theirs_range": [theirs_start + 1, theirs_end],
                "ours_lines": ours_lines[ours_start:ours_end],
                "theirs_lines": theirs_lines[theirs_start:theirs_end],
            }
        )
    patch = "".join(
        difflib.unified_diff(
            [f"{line}\n" for line in ours_lines],
            [f"{line}\n" for line in theirs_lines],
            fromfile=f"ours/{filename}",
            tofile=f"theirs/{filename}",
        )
    )
    return blocks, patch


def decide_merge(
    *,
    base_sha256: str | None,
    remote_sha256: str,
    local_sha256: str | None,
    local_text: str | None,
    remote_text: str,
    filename: str,
) -> dict[str, Any]:
    """Classify the merge; conflicts carry structured blocks, never a winner."""
    if local_sha256 == remote_sha256 or remote_sha256 == base_sha256:
        return {"merge_status": "up_to_date"}
    if local_sha256 == base_sha256:
        return {"merge_status": "fast_forward"}
    if base_sha256 is None:
        merge_status = "no_common_base"
    else:
        merge_status = "conflict"
    blocks, patch = _conflict_blocks(local_text or "", remote_text, filename)
    return {
        "merge_status": merge_status,
        "conflict": {"blocks": blocks, "unified_diff": patch},
    }


class GuidanceSyncService:
    """Persist imports, drive editor-chain commits, and keep value-free receipts."""

    def __init__(
        self,
        database: str | Path,
        *,
        identities: ProjectIdentityStore,
        profiles: ProjectProfileStore,
    ) -> None:
        self.database = Path(database)
        self.database.parent.mkdir(parents=True, exist_ok=True)
        self.identities = identities
        self.profiles = profiles
        self._lock = Lock()
        with self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS guidance_sync_imports (
                    import_id TEXT PRIMARY KEY,
                    source_host_id TEXT NOT NULL,
                    source_project_id TEXT NOT NULL,
                    portable_key TEXT NOT NULL,
                    local_project_id TEXT,
                    relative_path TEXT NOT NULL,
                    base_sha256 TEXT,
                    remote_sha256 TEXT NOT NULL,
                    import_local_sha256 TEXT,
                    merge_status TEXT NOT NULL,
                    status TEXT NOT NULL,
                    content BLOB NOT NULL,
                    conflict_json TEXT,
                    result_code TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS guidance_sync_receipts (
                    receipt_id TEXT PRIMARY KEY,
                    import_id TEXT,
                    direction TEXT NOT NULL,
                    source_host_id TEXT NOT NULL,
                    source_project_id TEXT NOT NULL,
                    portable_key TEXT NOT NULL,
                    local_host_id TEXT NOT NULL,
                    local_portable_key TEXT,
                    relative_path TEXT NOT NULL,
                    result_code TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_guidance_sync_receipts_created
                ON guidance_sync_receipts(created_at DESC);
                """
            )

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database, timeout=30)
        connection.row_factory = sqlite3.Row
        return connection

    @staticmethod
    def _read_local_raw(target: Path) -> bytes | None:
        if not target.exists():
            return None
        if not target.is_file():
            raise GuidanceSyncError("Guidance sync target is not a regular file")
        raw = target.read_bytes()
        if len(raw) > MAX_CONTENT_BYTES:
            raise GuidanceSyncError("Local AGENTS rule exceeds the editable size limit")
        return raw

    @classmethod
    def _read_local(cls, target: Path) -> str | None:
        raw = cls._read_local_raw(target)
        return raw.decode("utf-8", errors="replace") if raw is not None else None

    def export_bundle(
        self,
        project_path: str | Path,
        *,
        relative_path: str = "AGENTS.md",
        base_version_id: str | None = None,
        base_sha256: str | None = None,
        base_current: bool = False,
        share_content: str | None = None,
    ) -> dict[str, Any]:
        """Export one explicitly selected rule version as a portable bundle."""
        project = Path(project_path).resolve()
        directory, filename = _normalize_relative(relative_path)
        target = ProjectGuidanceEditor.target(project, project / directory, filename)
        identity = self.identities.get_or_create(project)
        portable_key = identity.get("portable_key")
        if not portable_key:
            raise GuidanceSyncError(
                "Project has no portable Git identity for cross-host sync"
            )
        current_text = self._read_local(target)
        current_sha256 = rule_sha256(current_text)
        selected = sum(
            1 for chosen in (base_version_id, base_sha256, base_current) if chosen
        )
        if selected != 1:
            raise GuidanceSyncError(
                "Export requires exactly one explicit base selection"
            )
        base_content: str | None = None
        if base_version_id is not None:
            version = self.profiles.guidance_version(project, target, base_version_id)
            if version is None:
                raise GuidanceSyncError("Selected guidance history version not found")
            base_sha256 = str(version["sha256"])
            base_content = str(version["content"])
        elif base_sha256 is not None:
            if base_sha256 == current_sha256:
                base_content = current_text
            else:
                matches = [
                    item
                    for item in self.profiles.guidance_versions(
                        project, target, limit=100
                    )
                    if item["sha256"] == base_sha256
                ]
                if not matches:
                    raise GuidanceSyncError(
                        "Selected base hash is not a known rule version"
                    )
                version = self.profiles.guidance_version(
                    project, target, str(matches[0]["version_id"])
                )
                base_content = str(version["content"]) if version else None
        else:
            base_sha256 = current_sha256
            base_content = current_text
        content = share_content if share_content is not None else base_content
        if content is None:
            raise GuidanceSyncError("Selected base version has no content to share")
        bundle = build_guidance_bundle(
            source_host_id=self.identities.host_id(),
            source_project_id=str(identity["project_id"]),
            portable_key=str(portable_key),
            relative_path=(
                filename if directory == "." else f"{directory}/{filename}"
            ),
            base_sha256=base_sha256,
            local_sha256=current_sha256,
            content=content,
        )
        self._record_receipt(
            import_id=None,
            direction="export",
            source_host_id=self.identities.host_id(),
            source_project_id=str(identity["project_id"]),
            portable_key=str(portable_key),
            relative_path=bundle["project"]["relative_path"],
            result_code="exported",
            local_portable_key=str(portable_key),
        )
        return bundle

    def import_bundle(self, bundle: Any) -> dict[str, Any]:
        """Parse, bind, and classify one bundle; retries return the same record."""
        verified = verify_guidance_bundle(bundle)
        existing = self._row(verified["transfer_id"])
        if existing is not None:
            return existing
        project = verified["project"]
        portable_key = str(project["portable_key"])
        local_path = self.identities.resolve_external(
            str(project["host_id"]), str(project["project_id"]), portable_key
        )
        if local_path is None:
            candidates = [
                str(path) for path in self.identities.resolve_portable(portable_key)
            ]
            raise GuidanceSyncBindingRequired(portable_key, candidates)
        directory, filename = _normalize_relative(project["relative_path"])
        target = ProjectGuidanceEditor.target(local_path, local_path / directory, filename)
        local_text = self._read_local(target)
        local_sha256 = rule_sha256(local_text)
        decision = decide_merge(
            base_sha256=verified["base_sha256"],
            remote_sha256=str(verified["remote_sha256"]),
            local_sha256=local_sha256,
            local_text=local_text,
            remote_text=str(verified["content"]),
            filename=filename,
        )
        local_identity = self.identities.get_or_create(local_path)
        now = _now()
        status = "applied" if decision["merge_status"] == "up_to_date" else "pending"
        result_code = (
            "up_to_date" if decision["merge_status"] == "up_to_date" else None
        )
        with self._lock, self._connect() as connection:
            cursor = connection.execute(
                "INSERT OR IGNORE INTO guidance_sync_imports VALUES "
                "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    verified["transfer_id"],
                    str(project["host_id"]),
                    str(project["project_id"]),
                    portable_key,
                    str(local_identity["project_id"]),
                    str(project["relative_path"]),
                    verified["base_sha256"],
                    str(verified["remote_sha256"]),
                    local_sha256,
                    decision["merge_status"],
                    status,
                    str(verified["content"]).encode("utf-8"),
                    (
                        json.dumps(decision["conflict"], ensure_ascii=False)
                        if decision.get("conflict")
                        else None
                    ),
                    result_code,
                    now,
                    now,
                ),
            )
        record = self._row(verified["transfer_id"])
        assert record is not None
        if status == "applied" and cursor.rowcount == 1:
            self._record_receipt(
                import_id=record["import_id"],
                direction="import",
                source_host_id=record["source_host_id"],
                source_project_id=record["source_project_id"],
                portable_key=record["portable_key"],
                relative_path=record["relative_path"],
                result_code="up_to_date",
                local_portable_key=local_identity.get("portable_key"),
            )
            record = self._row(verified["transfer_id"])
            assert record is not None
        return record

    def prepare_commit(
        self, import_id: str, resolved_content: str | None = None
    ) -> dict[str, Any]:
        """Resolve the pending write plan without touching the file."""
        record = self._row(str(import_id))
        if record is None:
            raise GuidanceSyncError("Guidance sync import not found")
        if record["status"] != "pending":
            raise GuidanceSyncError(
                f"Guidance sync import is already {record['status']}"
            )
        merge_status = record["merge_status"]
        if merge_status == "fast_forward":
            if resolved_content is not None:
                raise GuidanceSyncError(
                    "Fast-forward imports apply the shared content unchanged"
                )
            content = record["content"]
        else:
            if resolved_content is None:
                raise GuidanceSyncError(
                    "Conflicted imports require an explicit resolved content"
                )
            content = resolved_content
        project_path = self.identities.resolve(str(record["local_project_id"]))
        if project_path is None:
            raise GuidanceSyncError("Bound local project is no longer available")
        directory, filename = _normalize_relative(record["relative_path"])
        target = ProjectGuidanceEditor.target(
            project_path, project_path / directory, filename
        )
        raw = self._read_local_raw(target)
        current_sha256 = rule_sha256(
            raw.decode("utf-8", errors="replace") if raw is not None else None
        )
        if current_sha256 != record["import_local_sha256"]:
            raise GuidanceSyncConflictError(
                "Local AGENTS rule changed since the import; review and retry"
            )
        return {
            "import_id": record["import_id"],
            "project_path": project_path,
            "target": target,
            "content": content,
            "expected_sha256": ProjectGuidanceEditor.revision(raw),
            "merge_status": merge_status,
        }

    def commit(
        self,
        import_id: str,
        *,
        editor: ProjectGuidanceEditor,
        thread_id: str,
        resolved_content: str | None = None,
    ) -> dict[str, Any]:
        """Re-submit the merged body through the full editor preview/apply chain."""
        plan = self.prepare_commit(import_id, resolved_content)
        preview = editor.preview(
            plan["target"], plan["content"], plan["expected_sha256"], thread_id
        )
        result = editor.apply(
            plan["target"],
            plan["content"],
            plan["expected_sha256"],
            thread_id,
            preview["preview_token"],
        )
        if result["changed"]:
            before_content = result.pop("_before_content")
            after_content = result.pop("_after_content")
            self.profiles.record_guidance_versions(
                plan["project_path"],
                thread_id=thread_id,
                target_path=plan["target"],
                versions=[
                    (result["before_sha256"], before_content),
                    (result["after_sha256"], after_content),
                ],
            )
        else:
            result.pop("_before_content", None)
            result.pop("_after_content", None)
        result_code = {
            "fast_forward": "fast_forward_applied",
            "conflict": "conflict_resolved_applied",
            "no_common_base": "no_common_base_resolved_applied",
        }[plan["merge_status"]]
        record = self._finalize(
            plan["import_id"], status="applied", result_code=result_code
        )
        receipt = self._record_receipt(
            import_id=plan["import_id"],
            direction="import",
            source_host_id=record["source_host_id"],
            source_project_id=record["source_project_id"],
            portable_key=record["portable_key"],
            relative_path=record["relative_path"],
            result_code=result_code,
        )
        return {
            "import_id": plan["import_id"],
            "merge_status": plan["merge_status"],
            "result_code": result_code,
            "before_sha256": result["before_sha256"],
            "after_sha256": result["after_sha256"],
            "changed": result["changed"],
            "receipt": receipt,
        }

    def discard_import(self, import_id: str) -> dict[str, Any]:
        """Explicitly drop a pending import; recovery keeps it pending instead."""
        record = self._row(str(import_id))
        if record is None:
            raise GuidanceSyncError("Guidance sync import not found")
        if record["status"] == "applied":
            raise GuidanceSyncError("Applied guidance sync imports cannot be discarded")
        if record["status"] == "pending":
            record = self._finalize(
                record["import_id"], status="discarded", result_code="discarded"
            )
            self._record_receipt(
                import_id=record["import_id"],
                direction="import",
                source_host_id=record["source_host_id"],
                source_project_id=record["source_project_id"],
                portable_key=record["portable_key"],
                relative_path=record["relative_path"],
                result_code="discarded",
            )
        return self._public(record, include_content=False)

    def imports(self, *, limit: int = 50) -> list[dict[str, Any]]:
        bounded = max(1, min(int(limit), 100))
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM guidance_sync_imports "
                "ORDER BY created_at DESC, import_id DESC LIMIT ?",
                (bounded,),
            ).fetchall()
        return [
            self._public(self._record_from(row), include_content=False) for row in rows
        ]

    def import_record(
        self, import_id: str, *, include_content: bool = True
    ) -> dict[str, Any] | None:
        record = self._row(str(import_id))
        if record is None:
            return None
        return self._public(record, include_content=include_content)

    def receipts(self, *, limit: int = 50) -> list[dict[str, Any]]:
        bounded = max(1, min(int(limit), 100))
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM guidance_sync_receipts "
                "ORDER BY created_at DESC, receipt_id DESC LIMIT ?",
                (bounded,),
            ).fetchall()
        return [dict(row) for row in rows]

    def _finalize(self, import_id: str, *, status: str, result_code: str) -> dict[str, Any]:
        with self._lock, self._connect() as connection:
            connection.execute(
                "UPDATE guidance_sync_imports SET status = ?, result_code = ?, "
                "updated_at = ? WHERE import_id = ?",
                (status, result_code, _now(), import_id),
            )
        record = self._row(import_id)
        assert record is not None
        return record

    def _row(self, import_id: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM guidance_sync_imports WHERE import_id = ?",
                (str(import_id),),
            ).fetchone()
        return self._record_from(row) if row is not None else None

    @staticmethod
    def _record_from(row: sqlite3.Row) -> dict[str, Any]:
        item = dict(row)
        content = bytes(item.pop("content"))
        item["content"] = content.decode("utf-8", errors="replace")
        conflict = item.pop("conflict_json")
        item["conflict"] = json.loads(conflict) if conflict else None
        return item

    @staticmethod
    def _public(record: dict[str, Any], *, include_content: bool) -> dict[str, Any]:
        public = dict(record)
        if not include_content:
            public.pop("content", None)
            public.pop("conflict", None)
        return public

    def _record_receipt(
        self,
        *,
        import_id: str | None,
        direction: str,
        source_host_id: str,
        source_project_id: str,
        portable_key: str,
        relative_path: str,
        result_code: str,
        local_portable_key: str | None = None,
    ) -> dict[str, Any]:
        """Append a value-free receipt; never persists rule content or paths."""
        receipt = {
            "receipt_id": f"guidance_sync_receipt_{uuid4().hex}",
            "import_id": import_id,
            "direction": direction,
            "source_host_id": source_host_id,
            "source_project_id": source_project_id,
            "portable_key": portable_key,
            "local_host_id": self.identities.host_id(),
            "local_portable_key": local_portable_key,
            "relative_path": relative_path,
            "result_code": result_code,
            "created_at": _now(),
        }
        with self._lock, self._connect() as connection:
            connection.execute(
                "INSERT INTO guidance_sync_receipts VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                tuple(receipt.values()),
            )
        return receipt

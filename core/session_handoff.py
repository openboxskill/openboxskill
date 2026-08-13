"""Portable, content-only Session handoff bundles."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import PurePosixPath
from typing import Any

SCHEMA_VERSION = 1
MAX_MESSAGES = 200
MAX_CONTENT_CHARS = 50_000
MAX_BUNDLE_BYTES = 1_000_000
MAX_MESSAGE_BYTES = 900_000
_OPAQUE_ID = re.compile(r"^[A-Za-z0-9_.-]{1,200}$")
_PORTABLE_KEY = re.compile(r"^git_[0-9a-f]{64}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")


class SessionHandoffError(ValueError):
    """The handoff bundle is unsafe, malformed, or has lost integrity."""


def _canonical(value: dict[str, Any]) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def _relative(value: Any, *, default: str = ".") -> str:
    text = str(value or default).replace("\\", "/").strip() or default
    path = PurePosixPath(text)
    if path.is_absolute() or ".." in path.parts or ":" in text:
        raise SessionHandoffError("Project-relative handoff path is invalid")
    normalized = path.as_posix()
    return "." if normalized in {"", "."} else normalized


def _public_messages(messages: Any) -> list[dict[str, str]]:
    result: list[dict[str, str]] = []
    remaining = MAX_MESSAGE_BYTES
    for item in reversed(list(messages or [])[-MAX_MESSAGES:]):
        if not isinstance(item, dict) or item.get("role") not in {"user", "assistant"}:
            continue
        content = item.get("content")
        if not isinstance(content, str):
            continue
        encoded = content[:MAX_CONTENT_CHARS].encode("utf-8")
        if len(encoded) > remaining:
            encoded = encoded[:remaining]
        public_content = encoded.decode("utf-8", errors="ignore")
        if not public_content and content:
            break
        result.append({"role": str(item["role"]), "content": public_content})
        remaining -= len(encoded)
        if remaining <= 0:
            break
    result.reverse()
    return result


def build_handoff_bundle(
    session: dict[str, Any],
    *,
    source_host_id: str,
    project_context: dict[str, Any],
) -> dict[str, Any]:
    """Create a path-free snapshot containing only public conversation content."""
    metadata = session.get("metadata") if isinstance(session.get("metadata"), dict) else {}
    use_source = bool(project_context.get("source_project_id"))
    project_id = project_context.get("source_project_id" if use_source else "project_id")
    project_host_id = project_context.get(
        "source_project_host_id" if use_source else "project_host_id"
    )
    portable_key = project_context.get(
        "source_portable_key" if use_source else "portable_key"
    )
    if not all(isinstance(value, str) and value for value in (project_id, project_host_id)):
        raise SessionHandoffError("Session project has no portable external identity")
    if project_host_id != source_host_id:
        raise SessionHandoffError("Session project identity belongs to another host")
    if not isinstance(portable_key, str) or not _PORTABLE_KEY.fullmatch(portable_key):
        raise SessionHandoffError("Session project has no portable Git identity")
    thread_id = str(session.get("thread_id") or "")
    if not _OPAQUE_ID.fullmatch(thread_id):
        raise SessionHandoffError("Source task identity is invalid")
    selected = [
        _relative(item)
        for item in list(project_context.get("selected_files") or [])[:20]
    ]
    public_snapshot = {
        "source_host_id": source_host_id,
        "source_thread_id": thread_id,
        "session": {
            "title": str(metadata.get("title") or "").strip()[:120] or None,
            "source_mode": metadata.get("collaboration_mode")
            if metadata.get("collaboration_mode") in {"plan", "build"}
            else "build",
            "messages": _public_messages(session.get("messages")),
        },
        "project": {
            "host_id": project_host_id,
            "project_id": project_id,
            "portable_key": portable_key,
            "relative_path": _relative(project_context.get("relative_path")),
            "selected_files": selected,
        },
    }
    revision = hashlib.sha256(_canonical(public_snapshot)).hexdigest()
    transfer_id = "handoff_" + hashlib.sha256(
        f"{source_host_id}\0{thread_id}\0{revision}".encode()
    ).hexdigest()
    unsigned = {
        "schema_version": SCHEMA_VERSION,
        "transfer_id": transfer_id,
        "source_revision": revision,
        **public_snapshot,
    }
    bundle = {**unsigned, "integrity_sha256": hashlib.sha256(_canonical(unsigned)).hexdigest()}
    if len(_canonical(bundle)) > MAX_BUNDLE_BYTES:
        raise SessionHandoffError("Session handoff bundle is too large")
    return bundle


def verify_handoff_bundle(value: Any) -> dict[str, Any]:
    """Validate limits, integrity, identifiers, paths, and the public message schema."""
    if not isinstance(value, dict) or len(_canonical(value)) > MAX_BUNDLE_BYTES:
        raise SessionHandoffError("Session handoff bundle is invalid or too large")
    if value.get("schema_version") != SCHEMA_VERSION:
        raise SessionHandoffError("Unsupported Session handoff schema")
    if set(value) != {
        "schema_version",
        "transfer_id",
        "source_revision",
        "source_host_id",
        "source_thread_id",
        "session",
        "project",
        "integrity_sha256",
    }:
        raise SessionHandoffError("Session handoff contains unsupported fields")
    integrity = value.get("integrity_sha256")
    unsigned = {key: item for key, item in value.items() if key != "integrity_sha256"}
    expected = hashlib.sha256(_canonical(unsigned)).hexdigest()
    if not isinstance(integrity, str) or not _SHA256.fullmatch(integrity) or integrity != expected:
        raise SessionHandoffError("Session handoff integrity check failed")
    source_host_id = value.get("source_host_id")
    source_thread_id = value.get("source_thread_id")
    revision = value.get("source_revision")
    if not all(
        isinstance(item, str) and _OPAQUE_ID.fullmatch(item)
        for item in (source_host_id, source_thread_id)
    ) or not isinstance(revision, str) or not _SHA256.fullmatch(revision):
        raise SessionHandoffError("Session handoff source identity is invalid")
    snapshot = {
        "source_host_id": source_host_id,
        "source_thread_id": source_thread_id,
        "session": value.get("session"),
        "project": value.get("project"),
    }
    if hashlib.sha256(_canonical(snapshot)).hexdigest() != revision:
        raise SessionHandoffError("Session handoff source revision is invalid")
    expected_transfer = "handoff_" + hashlib.sha256(
        f"{source_host_id}\0{source_thread_id}\0{revision}".encode()
    ).hexdigest()
    if value.get("transfer_id") != expected_transfer:
        raise SessionHandoffError("Session handoff transfer identity is invalid")
    project = value.get("project")
    session = value.get("session")
    if not isinstance(project, dict) or not isinstance(session, dict):
        raise SessionHandoffError("Session handoff content is invalid")
    if set(project) != {
        "host_id",
        "project_id",
        "portable_key",
        "relative_path",
        "selected_files",
    } or set(session) != {"title", "source_mode", "messages"}:
        raise SessionHandoffError("Session handoff contains unsupported content fields")
    if project.get("host_id") != source_host_id or not all(
        isinstance(project.get(key), str) and project.get(key)
        for key in ("project_id", "portable_key")
    ) or not _PORTABLE_KEY.fullmatch(str(project.get("portable_key"))):
        raise SessionHandoffError("Session handoff project identity is invalid")
    if not isinstance(project.get("relative_path"), str):
        raise SessionHandoffError("Session handoff project path is invalid")
    project["relative_path"] = _relative(project.get("relative_path"))
    selected = project.get("selected_files")
    if not isinstance(selected, list) or len(selected) > 20:
        raise SessionHandoffError("Session handoff selected files are invalid")
    if not all(isinstance(item, str) for item in selected):
        raise SessionHandoffError("Session handoff selected files are invalid")
    project["selected_files"] = [_relative(item) for item in selected]
    title = session.get("title")
    if title is not None and (not isinstance(title, str) or not title.strip() or len(title) > 120):
        raise SessionHandoffError("Session handoff title is invalid")
    if session.get("source_mode") not in {"plan", "build"}:
        raise SessionHandoffError("Session handoff mode is invalid")
    messages = session.get("messages")
    if not isinstance(messages, list) or len(messages) > MAX_MESSAGES:
        raise SessionHandoffError("Session handoff messages are invalid")
    for message in messages:
        if (
            not isinstance(message, dict)
            or set(message) != {"role", "content"}
            or message.get("role") not in {"user", "assistant"}
            or not isinstance(message.get("content"), str)
            or len(message["content"]) > MAX_CONTENT_CHARS
        ):
            raise SessionHandoffError("Session handoff message is invalid")
    return value


def destination_thread_id(bundle: dict[str, Any]) -> str:
    """Return the deterministic local identity used for retry-safe imports."""
    transfer_id = str(bundle["transfer_id"])
    return transfer_id

"""Portable subagent DAG payloads layered on verified Goal handoffs."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from core.goal_handoff import verify_goal_handoff_bundle

SCHEMA_VERSION = 1
MAX_DAG_NODES = 50
MAX_BUNDLE_BYTES = 1_500_000
_OPAQUE_ID = re.compile(r"^[A-Za-z0-9_.-]{1,200}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
EXPORT_STATUSES = {
    "pending",
    "ready",
    "complete",
    "incomplete",
    "blocked",
    "cancelled",
    "paused",
}
NODE_FIELDS = {
    "logical_task_id",
    "agent",
    "task_type",
    "depends_on",
    "status",
    "revision",
    "result_preview",
    "evidence_hash",
}


class SubagentHandoffError(ValueError):
    """The subagent DAG handoff bundle is malformed, unsafe, or corrupted."""


def _canonical(value: dict[str, Any]) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def _node_payload(task: dict[str, Any]) -> dict[str, Any]:
    """Project one DAG node into structure plus public bounded facts only."""
    status = str(task.get("status") or "pending")
    if status == "claimed":
        status = "pending"
    complete = status == "complete"
    preview = task.get("result_preview")
    return {
        "logical_task_id": str(task["logical_task_id"]),
        "agent": str(task["agent"]),
        "task_type": str(task["task_type"]),
        "depends_on": [str(item) for item in task.get("depends_on") or []],
        "status": status,
        "revision": int(task.get("revision") or 1),
        "result_preview": str(preview)[:1_000] if complete and preview else None,
        "evidence_hash": task.get("output_hash") if complete else None,
    }


def build_subagent_handoff_bundle(
    *,
    goal_bundle: dict[str, Any],
    dag_tasks: list[dict[str, Any]],
) -> dict[str, Any]:
    """Wrap a verified Goal handoff with a checkpoint-free DAG payload."""
    verified_goal = verify_goal_handoff_bundle(goal_bundle)
    dag = {
        "source_host_id": verified_goal["session_bundle"]["source_host_id"],
        "nodes": [_node_payload(task) for task in list(dag_tasks)[:MAX_DAG_NODES]],
    }
    revision = hashlib.sha256(
        _canonical(
            {
                "goal_transfer_id": verified_goal["transfer_id"],
                "subagent_dag": dag,
            }
        )
    ).hexdigest()
    transfer_id = "subagent_handoff_" + hashlib.sha256(
        f"{verified_goal['transfer_id']}\0{revision}".encode()
    ).hexdigest()
    unsigned = {
        "schema_version": SCHEMA_VERSION,
        "transfer_id": transfer_id,
        "source_revision": revision,
        "goal_bundle": verified_goal,
        "subagent_dag": dag,
    }
    bundle = {
        **unsigned,
        "integrity_sha256": hashlib.sha256(_canonical(unsigned)).hexdigest(),
    }
    if len(_canonical(bundle)) > MAX_BUNDLE_BYTES:
        raise SubagentHandoffError("Subagent handoff bundle is too large")
    return bundle


def verify_subagent_handoff_bundle(value: Any) -> dict[str, Any]:
    """Verify integrity and the exact structure-only DAG payload schema."""
    if not isinstance(value, dict):
        raise SubagentHandoffError("Subagent handoff bundle is invalid")
    try:
        encoded = _canonical(value)
    except (TypeError, ValueError) as exc:
        raise SubagentHandoffError("Subagent handoff bundle is invalid") from exc
    if len(encoded) > MAX_BUNDLE_BYTES:
        raise SubagentHandoffError("Subagent handoff bundle is too large")
    if set(value) != {
        "schema_version",
        "transfer_id",
        "source_revision",
        "goal_bundle",
        "subagent_dag",
        "integrity_sha256",
    } or value.get("schema_version") != SCHEMA_VERSION:
        raise SubagentHandoffError("Unsupported subagent handoff schema")
    integrity = value.get("integrity_sha256")
    unsigned = {key: item for key, item in value.items() if key != "integrity_sha256"}
    if (
        not isinstance(integrity, str)
        or not _SHA256.fullmatch(integrity)
        or hashlib.sha256(_canonical(unsigned)).hexdigest() != integrity
    ):
        raise SubagentHandoffError("Subagent handoff integrity check failed")
    try:
        goal_bundle = verify_goal_handoff_bundle(value["goal_bundle"])
    except ValueError as exc:
        raise SubagentHandoffError(str(exc)) from exc
    dag = value.get("subagent_dag")
    if not isinstance(dag, dict) or set(dag) != {"source_host_id", "nodes"}:
        raise SubagentHandoffError("Subagent handoff DAG payload is invalid")
    if dag.get("source_host_id") != goal_bundle["session_bundle"]["source_host_id"]:
        raise SubagentHandoffError("Subagent handoff host boundary is invalid")
    nodes = dag.get("nodes")
    if not isinstance(nodes, list) or len(nodes) > MAX_DAG_NODES:
        raise SubagentHandoffError("Subagent handoff DAG nodes are invalid")
    ids = [node.get("logical_task_id") for node in nodes if isinstance(node, dict)]
    if len(set(ids)) != len(nodes):
        raise SubagentHandoffError("Subagent handoff node identity is invalid")
    known = set(ids)
    for node in nodes:
        if not isinstance(node, dict) or set(node) != NODE_FIELDS:
            raise SubagentHandoffError("Subagent handoff DAG node is invalid")
        logical = node.get("logical_task_id")
        if not isinstance(logical, str) or not _OPAQUE_ID.fullmatch(logical):
            raise SubagentHandoffError("Subagent handoff node identity is invalid")
        if not all(
            isinstance(node.get(key), str) and _OPAQUE_ID.fullmatch(node[key])
            for key in ("agent", "task_type")
        ):
            raise SubagentHandoffError("Subagent handoff node labels are invalid")
        if node.get("status") not in EXPORT_STATUSES:
            raise SubagentHandoffError("Subagent handoff node status is invalid")
        revision_number = node.get("revision")
        if (
            not isinstance(revision_number, int)
            or isinstance(revision_number, bool)
            or revision_number < 1
        ):
            raise SubagentHandoffError("Subagent handoff node revision is invalid")
        preview = node.get("result_preview")
        if preview is not None and (
            not isinstance(preview, str) or len(preview) > 1_000
        ):
            raise SubagentHandoffError("Subagent handoff node result is invalid")
        evidence = node.get("evidence_hash")
        if evidence is not None and (
            not isinstance(evidence, str) or not _SHA256.fullmatch(evidence)
        ):
            raise SubagentHandoffError("Subagent handoff evidence hash is invalid")
        depends_on = node.get("depends_on")
        if not isinstance(depends_on, list) or len(depends_on) > 20 or not all(
            isinstance(item, str) and item in known and item != logical
            for item in depends_on
        ):
            raise SubagentHandoffError("Subagent handoff dependencies are invalid")
    graph = {
        str(node["logical_task_id"]): [str(item) for item in node["depends_on"]]
        for node in nodes
    }
    for start in graph:
        stack, seen = [start], set()
        while stack:
            for dep in graph.get(stack.pop(), []):
                if dep == start:
                    raise SubagentHandoffError("Subagent handoff DAG has a cycle")
                if dep not in seen:
                    seen.add(dep)
                    stack.append(dep)
    snapshot = {
        "goal_transfer_id": goal_bundle["transfer_id"],
        "subagent_dag": dag,
    }
    revision = value.get("source_revision")
    if not isinstance(revision, str) or not _SHA256.fullmatch(revision) or hashlib.sha256(
        _canonical(snapshot)
    ).hexdigest() != revision:
        raise SubagentHandoffError("Subagent handoff source revision is invalid")
    expected_transfer = "subagent_handoff_" + hashlib.sha256(
        f"{goal_bundle['transfer_id']}\0{revision}".encode()
    ).hexdigest()
    if value.get("transfer_id") != expected_transfer:
        raise SubagentHandoffError("Subagent handoff transfer identity is invalid")
    return value

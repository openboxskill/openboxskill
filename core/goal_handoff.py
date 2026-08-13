"""Portable Goal contracts layered on path-free Session handoffs."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from core.session_handoff import verify_handoff_bundle as verify_session_handoff

SCHEMA_VERSION = 1
MAX_BUNDLE_BYTES = 1_300_000
MAX_EVIDENCE_RECEIPTS = 50
_OPAQUE_ID = re.compile(r"^[A-Za-z0-9_.-]{1,200}$")
_SAFE_LABEL = re.compile(r"^[A-Za-z0-9_.-]{1,100}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")


class GoalHandoffError(ValueError):
    """A Goal handoff is malformed, unsafe, unsupported, or corrupted."""


def _canonical(value: dict[str, Any]) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def _texts(value: Any, *, limit: int) -> list[str]:
    if not isinstance(value, list) or len(value) > limit:
        raise GoalHandoffError("Goal handoff text list is invalid")
    result: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item.strip() or len(item) > 2_000:
            raise GoalHandoffError("Goal handoff text item is invalid")
        result.append(item.strip())
    return result


def evidence_receipts(evidence: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Project evidence into bounded facts without paths, commands, or raw output."""
    receipts: list[dict[str, Any]] = []
    for item in evidence[-MAX_EVIDENCE_RECEIPTS:]:
        if not isinstance(item, dict):
            continue
        receipt: dict[str, Any] = {"index": len(receipts)}
        for key in ("kind", "status"):
            value = item.get(key)
            if isinstance(value, str) and _SAFE_LABEL.fullmatch(value.strip()):
                receipt[key] = value.strip()
        if isinstance(item.get("passed"), bool):
            receipt["passed"] = item["passed"]
        if len(receipt) > 1:
            receipts.append(receipt)
    return receipts


def build_goal_handoff_bundle(
    *,
    session_bundle: dict[str, Any],
    goal: dict[str, Any],
    recent_evidence: list[dict[str, Any]],
    recoverable_boundary: dict[str, Any] | None,
) -> dict[str, Any]:
    """Build one composite semantic restart bundle."""
    verify_session_handoff(session_bundle)
    status = str(goal.get("status") or "")
    if status not in {"active", "paused", "blocked"}:
        raise GoalHandoffError("Only an unfinished Goal can be handed off")
    goal_id = str(goal.get("goal_id") or "")
    if not _OPAQUE_ID.fullmatch(goal_id):
        raise GoalHandoffError("Source Goal identity is invalid")
    try:
        goal_revision = int(goal.get("revision"))
    except (TypeError, ValueError) as exc:
        raise GoalHandoffError("Source Goal revision is invalid") from exc
    if goal_revision < 1:
        raise GoalHandoffError("Source Goal revision is invalid")
    objective = str(goal.get("objective") or "").strip()
    if not objective or len(objective) > 20_000:
        raise GoalHandoffError("Goal objective is invalid")
    boundary = {
        "kind": "semantic_restart",
        "source_checkpoint_status": "recoverable" if recoverable_boundary else "none",
        "last_node": None,
    }
    if recoverable_boundary:
        node = recoverable_boundary.get("last_node")
        normalized_node = str(node).strip() if node else ""
        boundary["last_node"] = (
            normalized_node if _SAFE_LABEL.fullmatch(normalized_node) else None
        )
    criteria = _texts(goal.get("success_criteria"), limit=20)
    if not criteria:
        raise GoalHandoffError("Goal handoff success criteria are required")
    public_goal = {
        "source_goal_id": goal_id,
        "source_goal_revision": goal_revision,
        "objective": objective,
        "success_criteria": criteria,
        "constraints": _texts(goal.get("constraints"), limit=20),
        "source_status": status,
        "auto_continue": bool(goal.get("auto_continue", True)),
        "evidence_receipts": evidence_receipts(recent_evidence),
    }
    snapshot = {
        "session_transfer_id": session_bundle["transfer_id"],
        "goal": public_goal,
        "execution_boundary": boundary,
    }
    revision = hashlib.sha256(_canonical(snapshot)).hexdigest()
    transfer_id = "goal_handoff_" + hashlib.sha256(
        (
            f"{session_bundle['source_host_id']}\0{goal_id}\0{revision}"
        ).encode()
    ).hexdigest()
    unsigned = {
        "schema_version": SCHEMA_VERSION,
        "transfer_id": transfer_id,
        "source_revision": revision,
        "session_bundle": session_bundle,
        "goal": public_goal,
        "execution_boundary": boundary,
    }
    bundle = {
        **unsigned,
        "integrity_sha256": hashlib.sha256(_canonical(unsigned)).hexdigest(),
    }
    if len(_canonical(bundle)) > MAX_BUNDLE_BYTES:
        raise GoalHandoffError("Goal handoff bundle is too large")
    return bundle


def verify_goal_handoff_bundle(value: Any) -> dict[str, Any]:
    """Verify exact schema, nested Session integrity, Goal contract, and identity."""
    if not isinstance(value, dict):
        raise GoalHandoffError("Goal handoff bundle is invalid")
    try:
        encoded = _canonical(value)
    except (TypeError, ValueError) as exc:
        raise GoalHandoffError("Goal handoff bundle is invalid") from exc
    if len(encoded) > MAX_BUNDLE_BYTES:
        raise GoalHandoffError("Goal handoff bundle is too large")
    if set(value) != {
        "schema_version",
        "transfer_id",
        "source_revision",
        "session_bundle",
        "goal",
        "execution_boundary",
        "integrity_sha256",
    } or value.get("schema_version") != SCHEMA_VERSION:
        raise GoalHandoffError("Unsupported Goal handoff schema")
    integrity = value.get("integrity_sha256")
    unsigned = {key: item for key, item in value.items() if key != "integrity_sha256"}
    if (
        not isinstance(integrity, str)
        or not _SHA256.fullmatch(integrity)
        or hashlib.sha256(_canonical(unsigned)).hexdigest() != integrity
    ):
        raise GoalHandoffError("Goal handoff integrity check failed")
    try:
        session = verify_session_handoff(value["session_bundle"])
    except ValueError as exc:
        raise GoalHandoffError(str(exc)) from exc
    goal = value.get("goal")
    boundary = value.get("execution_boundary")
    if not isinstance(goal, dict) or set(goal) != {
        "source_goal_id",
        "source_goal_revision",
        "objective",
        "success_criteria",
        "constraints",
        "source_status",
        "auto_continue",
        "evidence_receipts",
    }:
        raise GoalHandoffError("Goal handoff contract is invalid")
    if not isinstance(boundary, dict) or set(boundary) != {
        "kind",
        "source_checkpoint_status",
        "last_node",
    }:
        raise GoalHandoffError("Goal handoff execution boundary is invalid")
    if boundary.get("kind") != "semantic_restart" or boundary.get(
        "source_checkpoint_status"
    ) not in {"none", "recoverable"}:
        raise GoalHandoffError("Goal handoff execution boundary is invalid")
    node = boundary.get("last_node")
    if node is not None and (
        not isinstance(node, str) or not _SAFE_LABEL.fullmatch(node)
    ):
        raise GoalHandoffError("Goal handoff last node is invalid")
    goal_id = goal.get("source_goal_id")
    objective = goal.get("objective")
    if not isinstance(goal_id, str) or not _OPAQUE_ID.fullmatch(goal_id):
        raise GoalHandoffError("Goal handoff identity is invalid")
    if not isinstance(objective, str) or not objective.strip() or len(objective) > 20_000:
        raise GoalHandoffError("Goal handoff objective is invalid")
    revision_number = goal.get("source_goal_revision")
    if not isinstance(revision_number, int) or isinstance(revision_number, bool) or revision_number < 1:
        raise GoalHandoffError("Goal handoff source revision is invalid")
    if goal.get("source_status") not in {"active", "paused", "blocked"} or not isinstance(
        goal.get("auto_continue"), bool
    ):
        raise GoalHandoffError("Goal handoff lifecycle is invalid")
    goal["success_criteria"] = _texts(goal.get("success_criteria"), limit=20)
    if not goal["success_criteria"]:
        raise GoalHandoffError("Goal handoff success criteria are required")
    goal["constraints"] = _texts(goal.get("constraints"), limit=20)
    receipts = goal.get("evidence_receipts")
    if not isinstance(receipts, list) or len(receipts) > MAX_EVIDENCE_RECEIPTS:
        raise GoalHandoffError("Goal handoff evidence receipts are invalid")
    for index, receipt in enumerate(receipts):
        if not isinstance(receipt, dict) or receipt.get("index") != index or not set(receipt) <= {
            "index",
            "kind",
            "status",
            "passed",
        }:
            raise GoalHandoffError("Goal handoff evidence receipt is invalid")
        if any(
            key in receipt
            and (
                not isinstance(receipt[key], str)
                or not _SAFE_LABEL.fullmatch(receipt[key])
            )
            for key in ("kind", "status")
        ) or ("passed" in receipt and not isinstance(receipt["passed"], bool)):
            raise GoalHandoffError("Goal handoff evidence receipt is invalid")
    snapshot = {
        "session_transfer_id": session["transfer_id"],
        "goal": goal,
        "execution_boundary": boundary,
    }
    revision = value.get("source_revision")
    if not isinstance(revision, str) or not _SHA256.fullmatch(revision) or hashlib.sha256(
        _canonical(snapshot)
    ).hexdigest() != revision:
        raise GoalHandoffError("Goal handoff source revision is invalid")
    expected_transfer = "goal_handoff_" + hashlib.sha256(
        f"{session['source_host_id']}\0{goal_id}\0{revision}".encode()
    ).hexdigest()
    if value.get("transfer_id") != expected_transfer:
        raise GoalHandoffError("Goal handoff transfer identity is invalid")
    return value

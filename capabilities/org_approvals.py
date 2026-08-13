"""Organization-scoped approvals: signed responses bound to one request.

Requests carry a single-use nonce, an expiry, and SHA-256 hashes of the
run/tool-call/arguments they authorize — never the argument values themselves.
Responses are Ed25519-signed by an approver listed in the currently verified
organization policy and are bound to the request hash, so they cannot be
replayed, moved across runs, or used after argument substitution.

Offline behavior is declared by the organization policy: ``auto_deny`` keeps
the unattended default, ``local_approval`` falls back to the device-local
approval gate. Without an active organization policy the caller keeps its
existing behavior (``None``). Read-only tools never enter this path, so an
unavailable approval service cannot block them.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
from base64 import b64decode, b64encode
from binascii import Error as Base64Error
from pathlib import Path
from typing import Any
from uuid import uuid4

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

from capabilities.org_policy import (
    OrgPolicyError,
    OrgPolicyStore,
    canonical_json,
    decode_public_key,
)

SCHEMA_VERSION = 1
ORG_APPROVAL_RESPONSE_TYPE = "bigbox-org-approval-response"
MAX_TTL_SECONDS = 3_600.0
_SUMMARY_LIMIT = 500


class OrgApprovalError(PermissionError):
    """An organization approval step failed; ``reason`` is a stable code."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason


def sign_approval_response(
    payload: dict[str, Any], private_key: Ed25519PrivateKey
) -> dict[str, Any]:
    """Approver-side tooling: sign one response envelope for a request."""
    envelope = {
        "schema_version": SCHEMA_VERSION,
        "type": ORG_APPROVAL_RESPONSE_TYPE,
        **payload,
    }
    signature = private_key.sign(canonical_json(envelope))
    return {**envelope, "signature": b64encode(signature).decode("ascii")}


class OrgApprovalGate:
    """Live escalation from a local broker denial to organization approval.

    Returns ``None`` when the organization path does not apply (no active
    policy or the request is outside its declared scope) so the caller keeps
    the local broker's decision unchanged. It only ever returns "approved"
    after a signed response passes execution-time argument/run binding, and
    never defaults to allow when the service misbehaves.
    """

    def __init__(
        self,
        service: OrgApprovalService,
        *,
        host_id: str | None = None,
        project_key: str | None = None,
        project_key_resolver: Any = None,
        poll_interval: float = 0.05,
        sleeper: Any = time.sleep,
    ) -> None:
        self.service = service
        self.host_id = host_id
        self.project_key = project_key
        self._project_key_resolver = project_key_resolver
        self.poll_interval = poll_interval
        self._sleeper = sleeper

    def _active_project_key(self) -> str | None:
        """Resolve the live project selector; falls back to the static key."""
        if self._project_key_resolver is None:
            return self.project_key
        try:
            resolved = self._project_key_resolver()
        except Exception:  # noqa: BLE001 - selector failure must not grant scope
            return None
        return resolved if isinstance(resolved, str) and resolved else None

    def escalate(
        self,
        *,
        decision: str,
        run_id: str,
        tool_call_id: str,
        tool_name: str,
        risk_level: str,
        summary: str,
        arguments_preview: dict[str, str],
        arguments: dict[str, Any],
        timeout_seconds: float,
    ) -> str | None:
        """Escalate one denied/timed-out local decision; never widens authority."""
        if decision not in {"denied", "timeout"}:
            return None
        behavior: str | None = None
        project_key = self._active_project_key()
        try:
            behavior = self.service.offline_behavior(
                host_id=self.host_id, project_key=project_key
            )
            request = self.service.create_request(
                run_id=run_id,
                tool_call_id=tool_call_id,
                tool_name=tool_name,
                risk_level=risk_level,
                summary=summary,
                arguments_preview=arguments_preview,
                arguments=arguments,
                ttl_seconds=min(float(timeout_seconds), MAX_TTL_SECONDS),
                host_id=self.host_id,
                project_key=project_key,
            )
        except OrgApprovalError:
            # No active policy or outside the declared scope: unchanged behavior.
            return None
        except Exception:  # noqa: BLE001 - service failure uses offline semantics
            return decision if behavior == "local_approval" else "denied"
        outcome = self._wait_for_decision(
            request["request_id"],
            deadline=min(float(request["expires_at"]), time.time() + float(timeout_seconds)),
        )
        if outcome != "approved":
            return "denied"
        try:
            self.service.authorize(
                request["request_id"],
                run_id=run_id,
                tool_call_id=tool_call_id,
                arguments=arguments,
            )
        except OrgApprovalError:
            return "denied"
        return "approved"

    def _wait_for_decision(self, request_id: str, *, deadline: float) -> str:
        while time.time() < deadline:
            try:
                status = self.service.get(request_id)["status"]
            except OrgApprovalError:
                return "denied"
            if status == "approved":
                return "approved"
            if status != "pending":
                return "denied"
            self._sleeper(self.poll_interval)
        return "denied"


class OrgApprovalService:
    """Durable, value-free organization approval requests and responses."""

    def __init__(self, database: str | Path, policy_store: OrgPolicyStore) -> None:
        self.database = Path(database)
        self.database.parent.mkdir(parents=True, exist_ok=True)
        self.policy_store = policy_store
        self._lock = threading.Lock()
        with self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS org_approval_requests (
                    request_id TEXT PRIMARY KEY,
                    request_hash TEXT NOT NULL UNIQUE,
                    nonce TEXT NOT NULL UNIQUE,
                    org_id TEXT NOT NULL,
                    run_id TEXT NOT NULL,
                    tool_call_id TEXT NOT NULL,
                    tool_name TEXT NOT NULL,
                    risk_level TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    preview_json TEXT NOT NULL,
                    arguments_sha256 TEXT NOT NULL,
                    status TEXT NOT NULL,
                    approver_id TEXT,
                    created_at REAL NOT NULL,
                    expires_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS org_approval_nonces (
                    nonce TEXT PRIMARY KEY,
                    request_id TEXT NOT NULL,
                    approver_id TEXT NOT NULL,
                    used_at REAL NOT NULL
                );
                """
            )

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database, timeout=30)
        connection.row_factory = sqlite3.Row
        return connection

    # ---- policy-derived configuration ------------------------------------

    def _active_config(
        self,
        *,
        host_id: str | None,
        project_key: str | None,
    ) -> tuple[str, dict[str, Any]] | None:
        for layer in self.policy_store.layers(host_id=host_id, project_key=project_key):
            approvals = layer.get("approvals") or {}
            if layer["status"] == "active" and approvals.get("approvers"):
                return layer["org_id"], approvals
        return None

    def offline_behavior(
        self,
        *,
        host_id: str | None = None,
        project_key: str | None = None,
    ) -> str | None:
        """Declared offline semantics; ``None`` keeps existing device behavior."""
        for layer in self.policy_store.layers(host_id=host_id, project_key=project_key):
            if layer["status"] == "active":
                return (layer.get("approvals") or {}).get("offline", "auto_deny")
        return None

    # ---- requests -----------------------------------------------------------

    def create_request(
        self,
        *,
        run_id: str,
        tool_call_id: str,
        tool_name: str,
        risk_level: str,
        summary: str,
        arguments_preview: dict[str, str],
        arguments: dict[str, Any],
        ttl_seconds: float = 300.0,
        host_id: str | None = None,
        project_key: str | None = None,
        now: float | None = None,
    ) -> dict[str, Any]:
        """Persist one value-free request within the org approval scope."""
        config = self._active_config(host_id=host_id, project_key=project_key)
        if config is None:
            raise OrgApprovalError(
                "org_approval_unavailable",
                "No active organization policy allows organization approvals",
            )
        org_id, approvals = config
        risk_levels = approvals.get("risk_levels") or []
        tools = approvals.get("tools") or []
        if risk_levels and risk_level not in risk_levels:
            raise OrgApprovalError(
                "out_of_scope",
                "Organization approvals do not cover this risk level",
            )
        if not risk_levels:
            raise OrgApprovalError(
                "out_of_scope",
                "Organization policy declares no approvable risk levels",
            )
        if tools and tool_name not in tools:
            raise OrgApprovalError(
                "out_of_scope",
                "Organization approvals do not cover this tool",
            )
        if not 0 < float(ttl_seconds) <= MAX_TTL_SECONDS:
            raise OrgApprovalError("invalid", "Approval TTL must be bounded")
        created = time.time() if now is None else float(now)
        expires = created + float(ttl_seconds)
        arguments_digest = hashlib.sha256(canonical_json(arguments)).hexdigest()
        nonce = uuid4().hex
        request_id = f"orgappr_{uuid4().hex[:24]}"
        request_hash = hashlib.sha256(
            canonical_json(
                {
                    "org_id": org_id,
                    "run_id": str(run_id),
                    "tool_call_id": str(tool_call_id),
                    "tool_name": str(tool_name),
                    "arguments_sha256": arguments_digest,
                    "nonce": nonce,
                    "expires_at": expires,
                }
            )
        ).hexdigest()
        preview = {str(key): str(value)[:200] for key, value in arguments_preview.items()}
        with self._lock, self._connect() as connection:
            connection.execute(
                "INSERT INTO org_approval_requests VALUES "
                "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', NULL, ?, ?, ?)",
                (
                    request_id,
                    request_hash,
                    nonce,
                    org_id,
                    str(run_id),
                    str(tool_call_id),
                    str(tool_name),
                    str(risk_level)[:20],
                    str(summary)[:_SUMMARY_LIMIT],
                    json.dumps(preview, ensure_ascii=False, sort_keys=True),
                    arguments_digest,
                    created,
                    expires,
                    created,
                ),
            )
        return self.get(request_id)

    def get(self, request_id: str) -> dict[str, Any]:
        row = self._row(request_id)
        if row is None:
            raise OrgApprovalError("unknown_request", "Organization approval not found")
        return self._project(row)

    def pending(self) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM org_approval_requests "
                "WHERE status='pending' ORDER BY created_at"
            ).fetchall()
        return [self._project(row) for row in rows]

    def recover(self, *, now: float | None = None) -> int:
        """Expire requests whose window passed while the process was away."""
        moment = time.time() if now is None else float(now)
        with self._lock, self._connect() as connection:
            cursor = connection.execute(
                "UPDATE org_approval_requests SET status='expired', updated_at=? "
                "WHERE status='pending' AND expires_at < ?",
                (moment, moment),
            )
            return cursor.rowcount

    # ---- responses ----------------------------------------------------------

    def submit_response(
        self,
        request_id: str,
        envelope: Any,
        *,
        now: float | None = None,
        host_id: str | None = None,
        project_key: str | None = None,
    ) -> dict[str, Any]:
        """Verify one signed response and resolve the request exactly once."""
        moment = time.time() if now is None else float(now)
        if not isinstance(envelope, dict):
            raise OrgApprovalError("invalid", "Approval response must be an object")
        if envelope.get("schema_version") != SCHEMA_VERSION:
            raise OrgApprovalError("invalid", "Unsupported approval response schema")
        if envelope.get("type") != ORG_APPROVAL_RESPONSE_TYPE:
            raise OrgApprovalError("invalid", "Unsupported approval response type")
        decision = str(envelope.get("decision") or "")
        if decision not in {"approved", "denied"}:
            raise OrgApprovalError("invalid", "Approval decision must be approved/denied")
        approver_id = str(envelope.get("approver_id") or "").strip()
        if not approver_id:
            raise OrgApprovalError("invalid", "Approval response requires approver_id")
        row = self._row(request_id)
        if row is None:
            raise OrgApprovalError("unknown_request", "Organization approval not found")
        if row["status"] != "pending":
            if row["status"] == "expired":
                raise OrgApprovalError(
                    "expired", "Organization approval has expired"
                )
            raise OrgApprovalError(
                "already_resolved", "Organization approval was already resolved"
            )
        if moment > row["expires_at"]:
            self._set_status(request_id, "expired", expected="pending")
            raise OrgApprovalError("expired", "Organization approval has expired")
        if (
            str(envelope.get("request_hash") or "") != row["request_hash"]
            or str(envelope.get("nonce") or "") != row["nonce"]
        ):
            raise OrgApprovalError(
                "binding_mismatch", "Approval response is not bound to this request"
            )
        approver = self._approver(
            row["org_id"], approver_id, host_id=host_id, project_key=project_key
        )
        if approver is None:
            raise OrgApprovalError(
                "unknown_approver",
                "Approver is not listed in the verified organization policy",
            )
        try:
            signature = b64decode(str(envelope.get("signature") or ""), validate=True)
            signed = canonical_json(
                {key: value for key, value in envelope.items() if key != "signature"}
            )
            Ed25519PublicKey.from_public_bytes(
                decode_public_key(approver["public_key"])
            ).verify(signature, signed)
        except (InvalidSignature, OrgPolicyError, ValueError, Base64Error) as exc:
            raise OrgApprovalError(
                "bad_signature", "Approval response signature is invalid"
            ) from exc
        with self._lock, self._connect() as connection:
            cursor = connection.execute(
                "INSERT INTO org_approval_nonces VALUES (?, ?, ?, ?) "
                "ON CONFLICT(nonce) DO NOTHING",
                (row["nonce"], request_id, approver_id, moment),
            )
            if cursor.rowcount != 1:
                raise OrgApprovalError(
                    "replay", "Approval nonce was already consumed"
                )
            updated = connection.execute(
                "UPDATE org_approval_requests SET status=?, approver_id=?, "
                "updated_at=? WHERE request_id=? AND status='pending'",
                (decision, approver_id, moment, request_id),
            )
            if updated.rowcount != 1:
                raise OrgApprovalError(
                    "already_resolved", "Organization approval was already resolved"
                )
        return {"request_id": request_id, "decision": decision, "approver_id": approver_id}

    def authorize(
        self,
        request_id: str,
        *,
        run_id: str,
        tool_call_id: str,
        arguments: dict[str, Any],
        now: float | None = None,
    ) -> dict[str, Any]:
        """Execution-time binding: same run, same tool call, same arguments."""
        moment = time.time() if now is None else float(now)
        row = self._row(request_id)
        if row is None:
            raise OrgApprovalError("unknown_request", "Organization approval not found")
        if row["status"] != "approved":
            raise OrgApprovalError(
                "not_approved", "Organization approval is not in an approved state"
            )
        if moment > row["expires_at"]:
            raise OrgApprovalError("expired", "Organization approval has expired")
        if row["run_id"] != str(run_id) or row["tool_call_id"] != str(tool_call_id):
            raise OrgApprovalError(
                "binding_mismatch", "Organization approval belongs to another run"
            )
        digest = hashlib.sha256(canonical_json(arguments)).hexdigest()
        if digest != row["arguments_sha256"]:
            raise OrgApprovalError(
                "binding_mismatch", "Arguments changed after organization approval"
            )
        return {"request_id": request_id, "decision": "approved"}

    # ---- projections ---------------------------------------------------------

    @staticmethod
    def mobile_projection(request: dict[str, Any]) -> dict[str, Any]:
        """Cross-host payload: risk level, redacted summary, expiry only."""
        return {
            "request_id": request["request_id"],
            "risk_level": request["risk_level"],
            "summary": str(request.get("summary") or "")[:200],
            "expires_at": request["expires_at"],
        }

    def _approver(
        self,
        org_id: str,
        approver_id: str,
        *,
        host_id: str | None,
        project_key: str | None,
    ) -> dict[str, str] | None:
        for layer in self.policy_store.layers(host_id=host_id, project_key=project_key):
            if layer["org_id"] != org_id or layer["status"] != "active":
                continue
            for approver in (layer.get("approvals") or {}).get("approvers") or []:
                if approver["approver_id"] == approver_id:
                    return approver
        return None

    def _row(self, request_id: str) -> sqlite3.Row | None:
        with self._connect() as connection:
            return connection.execute(
                "SELECT * FROM org_approval_requests WHERE request_id=?",
                (request_id,),
            ).fetchone()

    def _set_status(self, request_id: str, status: str, *, expected: str) -> None:
        with self._lock, self._connect() as connection:
            connection.execute(
                "UPDATE org_approval_requests SET status=?, updated_at=? "
                "WHERE request_id=? AND status=?",
                (status, time.time(), request_id, expected),
            )

    @staticmethod
    def _project(row: sqlite3.Row) -> dict[str, Any]:
        """Value-free public view: hashes and redacted previews, no raw values."""
        return {
            "request_id": row["request_id"],
            "request_hash": row["request_hash"],
            "nonce": row["nonce"],
            "org_id": row["org_id"],
            "run_id": row["run_id"],
            "tool_call_id": row["tool_call_id"],
            "tool_name": row["tool_name"],
            "risk_level": row["risk_level"],
            "summary": row["summary"],
            "arguments_preview": json.loads(row["preview_json"]),
            "arguments_sha256": row["arguments_sha256"],
            "status": row["status"],
            "approver_id": row["approver_id"],
            "created_at": row["created_at"],
            "expires_at": row["expires_at"],
        }

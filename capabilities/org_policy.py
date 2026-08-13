"""Signed, versioned, revocable organization policy packages.

This is the reusable distribution layer (also consumed by the plugin/hook
organization policy work): canonical-JSON Ed25519 envelope verification,
monotonic revisions, key revocation, selector targeting, and value-free
application receipts. Only permission-tightening payload semantics live here;
other payload types reuse the envelope, store, and receipt machinery.

Fail-closed rules:
- A bad package (unknown signer, bad signature, tampering, regressed revision,
  outside its validity window) is never applied; the last verified package
  stays in effect.
- A stored package that becomes invalid (corruption, expiry, key revocation)
  blocks high-risk paths without touching read-only authority.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from base64 import b64decode, b64encode
from binascii import Error as Base64Error
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol
from uuid import uuid4

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

from capabilities.admin_permissions import (
    _normalize_roots,
    admin_policy_summary,
    merge_outer_permission_policy,
)
from capabilities.org_plugin_policy import (
    OrgPluginPolicyError,
    normalize_plugin_policy,
)
from capabilities.permission_rules import (
    normalize_command_prefixes,
    normalize_path_patterns,
)

SCHEMA_VERSION = 1
ORG_POLICY_TYPE = "bigbox-org-policy"
ORG_FAIL_CLOSED_STATUSES = frozenset(
    {"invalid_blocked", "expired_blocked", "revoked_blocked"}
)
_MODE_ORDER = {"off": 0, "controlled": 1, "full": 2}
_OFFLINE_BEHAVIORS = {"auto_deny", "local_approval"}
_MAX_SELECTORS = 200
_MAX_APPROVERS = 50
_MAX_LIST_ITEMS = 100


class OrgPolicyError(RuntimeError):
    """A policy package failed validation; ``reason`` is a stable code."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason


def canonical_json(value: Any) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")


def payload_hash(value: Any) -> str:
    return hashlib.sha256(canonical_json(value)).hexdigest()


def decode_public_key(value: str) -> bytes:
    try:
        raw = b64decode(str(value).strip(), validate=True)
    except (ValueError, Base64Error) as exc:
        raise OrgPolicyError("invalid", "Organization public key is not base64") from exc
    if len(raw) != 32:
        raise OrgPolicyError("invalid", "Organization public key must be Ed25519")
    return raw


def sign_policy_package(payload: dict[str, Any], private_key: Ed25519PrivateKey) -> dict:
    """Org-side tooling: wrap a payload in a signed envelope (no key material)."""
    envelope = {
        "schema_version": SCHEMA_VERSION,
        "type": ORG_POLICY_TYPE,
        **payload,
    }
    signature = private_key.sign(canonical_json(envelope))
    return {**envelope, "signature": b64encode(signature).decode("ascii")}


def parse_envelope(envelope: Any) -> dict[str, Any]:
    """Validate and normalize one envelope; never trusts the signature yet."""
    if not isinstance(envelope, dict):
        raise OrgPolicyError("invalid", "Organization policy envelope must be an object")
    if envelope.get("schema_version") != SCHEMA_VERSION:
        raise OrgPolicyError("invalid", "Unsupported organization policy schema")
    if envelope.get("type") != ORG_POLICY_TYPE:
        raise OrgPolicyError("invalid", "Unsupported organization policy type")
    org_id = str(envelope.get("org_id") or "").strip()
    if not org_id or len(org_id) > 120:
        raise OrgPolicyError("invalid", "Organization policy requires a bounded org_id")
    revision = envelope.get("revision")
    if isinstance(revision, bool) or not isinstance(revision, int) or revision < 1:
        raise OrgPolicyError("invalid", "Organization policy revision must be >= 1")
    not_before = _parse_instant(envelope.get("not_before"), "not_before")
    not_after = _parse_instant(envelope.get("not_after"), "not_after")
    if not_after <= not_before:
        raise OrgPolicyError("invalid", "Validity window must be positive")
    selectors = _normalize_selectors(envelope.get("selectors"))
    policy = _normalize_policy(envelope.get("policy"))
    approvals = _normalize_approvals(envelope.get("approvals"))
    plugin_policy = _normalize_plugin_payload(envelope.get("plugin_policy"))
    try:
        signature = b64decode(str(envelope.get("signature") or ""), validate=True)
    except (ValueError, Base64Error) as exc:
        raise OrgPolicyError("invalid", "Organization policy signature is missing") from exc
    return {
        "org_id": org_id,
        "revision": revision,
        "not_before": not_before,
        "not_after": not_after,
        "selectors": selectors,
        "policy": policy,
        "approvals": approvals,
        "plugin_policy": plugin_policy,
        "signature": signature,
        "signed_bytes": canonical_json(
            {key: value for key, value in envelope.items() if key != "signature"}
        ),
        "payload_hash": payload_hash(
            {key: value for key, value in envelope.items() if key != "signature"}
        ),
    }


def check_validity(parsed: dict[str, Any], now: datetime) -> None:
    if now < parsed["not_before"]:
        raise OrgPolicyError("not_yet_valid", "Organization policy is not valid yet")
    if now > parsed["not_after"]:
        raise OrgPolicyError("expired", "Organization policy has expired")


def selectors_match(
    selectors: dict[str, list[str]],
    *,
    host_id: str | None,
    project_key: str | None,
) -> bool:
    host_ids = selectors.get("host_ids") or []
    project_keys = selectors.get("project_keys") or []
    if host_ids and host_id not in host_ids:
        return False
    return not (project_keys and project_key not in project_keys)


def org_policy_summary(layer: dict[str, Any]) -> dict[str, Any]:
    """Value-free status projection safe for UI and receipts."""
    base = admin_policy_summary(
        {
            "status": (
                "active" if layer["status"] == "active" else "inactive"
            ),
            "revision": str(layer.get("revision") or ""),
            "policy": layer.get("policy") or {},
        }
    )
    return {
        "org_id": layer.get("org_id", ""),
        "status": layer["status"],
        "revision": layer.get("revision"),
        "payload_sha256": (layer.get("payload_hash") or "")[:16],
        "signature": layer.get("signature", "unsigned"),
        "not_before": _iso(layer.get("not_before")),
        "not_after": _iso(layer.get("not_after")),
        "selectors": layer.get("selectors") or {"host_ids": [], "project_keys": []},
        "applied_at": layer.get("applied_at"),
        "source": layer.get("source"),
        "offline_behavior": (layer.get("approvals") or {}).get("offline"),
        "approver_count": len((layer.get("approvals") or {}).get("approvers") or []),
        "tightening": {
            "counts": base["counts"],
            "max_command_mode": base["max_command_mode"],
            "manager_access_allowed": base["manager_access_allowed"],
            "roots_restricted": base["roots_restricted"],
        },
    }


def combine_org_summaries(summaries: list[dict[str, Any]]) -> dict[str, Any]:
    if not summaries:
        return {"status": "inactive", "orgs": []}
    priority = [
        "invalid_blocked",
        "revoked_blocked",
        "expired_blocked",
        "active",
        "not_yet_valid",
        "not_selected",
    ]
    statuses = {summary["status"] for summary in summaries}
    status = next((item for item in priority if item in statuses), "inactive")
    return {"status": status, "orgs": summaries}


def merge_org_permission_policies(
    user_policy: dict[str, Any],
    layers: list[dict[str, Any]],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Merge organization layers over the user/managed policy; deny-first only."""
    effective = dict(user_policy)
    summaries: list[dict[str, Any]] = []
    for layer in sorted(layers, key=lambda item: item.get("org_id", "")):
        summaries.append(org_policy_summary(layer))
        status = layer["status"]
        if status in {"inactive", "not_selected", "not_yet_valid"}:
            continue
        if status in ORG_FAIL_CLOSED_STATUSES:
            # Fail closed on high-risk paths only: command execution is cut,
            # while roots and read-only authority stay exactly as they were.
            effective = {**effective, "command_mode": "off"}
            continue
        outer = {
            "status": "active",
            "revision": str(layer["revision"]),
            "policy": layer["policy"],
        }
        effective, _ = merge_outer_permission_policy(
            effective,
            outer,
            summary_key=None,
            fail_closed_source="org_fail_closed",
            intersect_source="org_intersection",
        )
    combined = combine_org_summaries(summaries)
    return {**effective, "org_policy": combined}, combined


class OrgPolicyTransport(Protocol):
    """Reserved connector interface; encrypted remote transports plug in here."""

    def fetch_envelope(self) -> dict[str, Any]: ...


class LocalFileTransport:
    """Import one envelope from a local JSON file inside an authorized root."""

    def __init__(self, path: str | Path, *, allowed_root: str | Path) -> None:
        self.path = Path(path).expanduser().resolve()
        self.allowed_root = Path(allowed_root).expanduser().resolve()

    def fetch_envelope(self) -> dict[str, Any]:
        root = self.allowed_root
        if self.path != root and root not in self.path.parents:
            raise OrgPolicyError(
                "invalid", "Organization policy file is outside authorized roots"
            )
        try:
            envelope = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise OrgPolicyError("invalid", "Organization policy file is unreadable") from exc
        if not isinstance(envelope, dict):
            raise OrgPolicyError("invalid", "Organization policy file must be an object")
        return envelope


class OrgPolicyStore:
    """Per-device SQLite state: trusted org keys, verified policies, receipts."""

    def __init__(self, database: str | Path) -> None:
        self.database = Path(database)
        self.database.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS org_keys (
                    org_id TEXT PRIMARY KEY,
                    key_id TEXT NOT NULL,
                    label TEXT NOT NULL,
                    public_key TEXT NOT NULL,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL,
                    revoked_at TEXT
                );
                CREATE TABLE IF NOT EXISTS org_policies (
                    org_id TEXT PRIMARY KEY,
                    revision INTEGER NOT NULL,
                    payload_hash TEXT NOT NULL,
                    envelope_json TEXT NOT NULL,
                    source TEXT NOT NULL,
                    applied_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS org_events (
                    event_id TEXT PRIMARY KEY,
                    org_id TEXT NOT NULL,
                    action TEXT NOT NULL,
                    outcome TEXT NOT NULL,
                    reason TEXT,
                    revision INTEGER,
                    payload_hash TEXT,
                    created_at TEXT NOT NULL
                );
                """
            )

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database, timeout=30)
        connection.row_factory = sqlite3.Row
        return connection

    @staticmethod
    def _now() -> str:
        return datetime.now(UTC).isoformat()

    # ---- trust keys -----------------------------------------------------

    def add_key(self, org_id: str, public_key: str, *, label: str = "") -> dict[str, Any]:
        org_id = str(org_id).strip()
        if not org_id or len(org_id) > 120:
            raise OrgPolicyError("invalid", "Organization id must be bounded")
        raw = decode_public_key(public_key)
        key_id = hashlib.sha256(raw).hexdigest()[:24]
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO org_keys "
                "(org_id, key_id, label, public_key, enabled, created_at, revoked_at) "
                "VALUES (?, ?, ?, ?, 1, ?, NULL) "
                "ON CONFLICT(org_id) DO UPDATE SET key_id=excluded.key_id, "
                "label=excluded.label, public_key=excluded.public_key, "
                "enabled=1, revoked_at=NULL",
                (org_id, key_id, str(label)[:120], public_key.strip(), self._now()),
            )
            self._event(connection, org_id, "key_add", "ok", None, None, None)
        return self.key(org_id)

    def revoke_key(self, org_id: str) -> dict[str, Any]:
        with self._connect() as connection:
            cursor = connection.execute(
                "UPDATE org_keys SET enabled=0, revoked_at=? "
                "WHERE org_id=? AND enabled=1",
                (self._now(), org_id),
            )
            if cursor.rowcount != 1:
                raise KeyError(org_id)
            self._event(connection, org_id, "key_revoke", "ok", None, None, None)
        return self.key(org_id)

    def key(self, org_id: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT org_id, key_id, label, enabled, created_at, revoked_at "
                "FROM org_keys WHERE org_id=?",
                (org_id,),
            ).fetchone()
        return None if row is None else dict(row)

    def keys(self) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT org_id, key_id, label, enabled, created_at, revoked_at "
                "FROM org_keys ORDER BY org_id"
            ).fetchall()
        return [dict(row) for row in rows]

    def _key_secret(self, org_id: str) -> sqlite3.Row | None:
        with self._connect() as connection:
            return connection.execute(
                "SELECT * FROM org_keys WHERE org_id=?", (org_id,)
            ).fetchone()

    # ---- package intake ---------------------------------------------------

    def import_envelope(
        self,
        envelope: Any,
        *,
        now: datetime | None = None,
        source: str = "local_file",
    ) -> dict[str, Any]:
        """Verify and persist one package; bad packages never displace good ones."""
        now = now or datetime.now(UTC)
        try:
            parsed = parse_envelope(envelope)
        except OrgPolicyError as exc:
            org_id = ""
            if isinstance(envelope, dict):
                org_id = str(envelope.get("org_id") or "")[:120]
            self._record_import(org_id, None, None, "rejected", exc.reason)
            return {"status": "rejected", "reason": exc.reason, "org_id": org_id}
        org_id = parsed["org_id"]
        revision = parsed["revision"]
        digest = parsed["payload_hash"]

        def reject(reason: str) -> dict[str, Any]:
            self._record_import(org_id, revision, digest, "rejected", reason)
            return {
                "status": "rejected",
                "reason": reason,
                "org_id": org_id,
                "revision": revision,
            }

        key = self._key_secret(org_id)
        if key is None:
            return reject("unknown_signer")
        if not key["enabled"]:
            return reject("revoked_signer")
        try:
            Ed25519PublicKey.from_public_bytes(
                decode_public_key(key["public_key"])
            ).verify(parsed["signature"], parsed["signed_bytes"])
        except (InvalidSignature, OrgPolicyError, ValueError):
            return reject("bad_signature")
        try:
            check_validity(parsed, now)
        except OrgPolicyError as exc:
            return reject(exc.reason)
        existing = self._stored_row(org_id)
        if existing is not None:
            if revision < existing["revision"]:
                return reject("revision_regressed")
            if revision == existing["revision"]:
                if digest == existing["payload_hash"]:
                    return {
                        "status": "unchanged",
                        "org_id": org_id,
                        "revision": revision,
                    }
                return reject("revision_conflict")
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO org_policies "
                "(org_id, revision, payload_hash, envelope_json, source, applied_at) "
                "VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(org_id) DO UPDATE SET revision=excluded.revision, "
                "payload_hash=excluded.payload_hash, "
                "envelope_json=excluded.envelope_json, source=excluded.source, "
                "applied_at=excluded.applied_at",
                (
                    org_id,
                    revision,
                    digest,
                    json.dumps(envelope, ensure_ascii=False, sort_keys=True),
                    str(source)[:50],
                    self._now(),
                ),
            )
            self._event(connection, org_id, "apply", "applied", None, revision, digest)
        return {"status": "applied", "org_id": org_id, "revision": revision}

    def refresh(self, *, now: datetime | None = None) -> list[dict[str, Any]]:
        """Re-verify stored packages against current trust and wall-clock time."""
        results = []
        for layer in self.layers(now=now):
            with self._connect() as connection:
                self._event(
                    connection,
                    layer.get("org_id", ""),
                    "refresh",
                    layer["status"],
                    None if layer["status"] == "active" else layer["status"],
                    layer.get("revision"),
                    layer.get("payload_hash"),
                )
            results.append(
                {"org_id": layer.get("org_id", ""), "status": layer["status"]}
            )
        return results

    # ---- effective layers -------------------------------------------------

    def layers(
        self,
        *,
        host_id: str | None = None,
        project_key: str | None = None,
        now: datetime | None = None,
    ) -> list[dict[str, Any]]:
        now = now or datetime.now(UTC)
        result = []
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM org_policies ORDER BY org_id"
            ).fetchall()
        for row in rows:
            result.append(
                self._layer(row, host_id=host_id, project_key=project_key, now=now)
            )
        return result

    def needs_project_key(self) -> bool:
        """True when any stored policy uses project selectors (avoids git probes)."""
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT envelope_json FROM org_policies"
            ).fetchall()
        for row in rows:
            try:
                envelope = json.loads(row["envelope_json"])
                selectors = envelope.get("selectors") or {}
                if selectors.get("project_keys"):
                    return True
            except (TypeError, json.JSONDecodeError):
                return True
        return False

    def events(self, org_id: str | None = None, *, limit: int = 100) -> list[dict[str, Any]]:
        query = "SELECT * FROM org_events"
        values: tuple[str, ...] = ()
        if org_id is not None:
            query += " WHERE org_id = ?"
            values = (org_id,)
        query += " ORDER BY created_at DESC, event_id DESC LIMIT ?"
        with self._connect() as connection:
            rows = connection.execute(query, (*values, int(limit))).fetchall()
        return [dict(row) for row in rows]

    def _layer(
        self,
        row: sqlite3.Row,
        *,
        host_id: str | None,
        project_key: str | None,
        now: datetime,
    ) -> dict[str, Any]:
        base = {
            "org_id": row["org_id"],
            "revision": row["revision"],
            "payload_hash": row["payload_hash"],
            "applied_at": row["applied_at"],
            "source": row["source"],
        }
        try:
            parsed = parse_envelope(json.loads(row["envelope_json"]))
        except (OrgPolicyError, json.JSONDecodeError):
            return {**base, "status": "invalid_blocked", "signature": "invalid"}
        if parsed["payload_hash"] != row["payload_hash"]:
            return {**base, "status": "invalid_blocked", "signature": "invalid"}
        key = self._key_secret(row["org_id"])
        if key is None:
            return {**base, "status": "invalid_blocked", "signature": "unknown_signer"}
        if not key["enabled"]:
            # The payload hash still matches the bytes verified at import time,
            # so the last verified payload may keep enforcing (fail closed).
            return {
                **base,
                "status": "revoked_blocked",
                "signature": "revoked",
                "plugin_policy": parsed["plugin_policy"],
            }
        try:
            Ed25519PublicKey.from_public_bytes(
                decode_public_key(key["public_key"])
            ).verify(parsed["signature"], parsed["signed_bytes"])
        except (InvalidSignature, OrgPolicyError, ValueError):
            return {**base, "status": "invalid_blocked", "signature": "invalid"}
        if now > parsed["not_after"]:
            return {
                **base,
                "status": "expired_blocked",
                "signature": "verified",
                "selectors": parsed["selectors"],
                "approvals": parsed["approvals"],
                "plugin_policy": parsed["plugin_policy"],
            }
        if now < parsed["not_before"]:
            return {
                **base,
                "status": "not_yet_valid",
                "signature": "verified",
                "selectors": parsed["selectors"],
                "approvals": parsed["approvals"],
                "plugin_policy": parsed["plugin_policy"],
            }
        if not selectors_match(
            parsed["selectors"], host_id=host_id, project_key=project_key
        ):
            return {
                **base,
                "status": "not_selected",
                "signature": "verified",
                "selectors": parsed["selectors"],
                "approvals": parsed["approvals"],
                "plugin_policy": parsed["plugin_policy"],
            }
        return {
            **base,
            "status": "active",
            "signature": "verified",
            "selectors": parsed["selectors"],
            "policy": parsed["policy"],
            "approvals": parsed["approvals"],
            "plugin_policy": parsed["plugin_policy"],
            "not_before": parsed["not_before"],
            "not_after": parsed["not_after"],
        }

    def _stored_row(self, org_id: str) -> sqlite3.Row | None:
        with self._connect() as connection:
            return connection.execute(
                "SELECT * FROM org_policies WHERE org_id=?", (org_id,)
            ).fetchone()

    def _record_import(
        self,
        org_id: str,
        revision: int | None,
        digest: str | None,
        outcome: str,
        reason: str | None,
    ) -> None:
        with self._connect() as connection:
            self._event(connection, org_id, "import", outcome, reason, revision, digest)

    def _event(
        self,
        connection: sqlite3.Connection,
        org_id: str,
        action: str,
        outcome: str,
        reason: str | None,
        revision: int | None,
        digest: str | None,
    ) -> None:
        connection.execute(
            "INSERT INTO org_events VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                f"org_event_{uuid4().hex[:24]}",
                org_id,
                action,
                outcome,
                reason,
                revision,
                digest,
                self._now(),
            ),
        )


def _iso(value: Any) -> str | None:
    return value.isoformat() if isinstance(value, datetime) else None


def _parse_instant(value: Any, field: str) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise OrgPolicyError("invalid", f"Organization policy requires {field}")
    try:
        instant = datetime.fromisoformat(value.strip())
    except ValueError as exc:
        raise OrgPolicyError("invalid", f"Organization policy {field} is not ISO-8601") from exc
    if instant.tzinfo is None:
        instant = instant.replace(tzinfo=UTC)
    return instant


def _normalize_plugin_payload(raw: Any) -> dict[str, Any] | None:
    """Optional plugin/Hook tightening payload riding the same envelope."""
    if raw is None:
        return None
    try:
        return normalize_plugin_policy(raw)
    except OrgPluginPolicyError as exc:
        raise OrgPolicyError(
            "invalid", f"Organization plugin policy is invalid: {exc}"
        ) from exc


def _normalize_selectors(raw: Any) -> dict[str, list[str]]:
    if raw is None:
        return {"host_ids": [], "project_keys": []}
    if not isinstance(raw, dict):
        raise OrgPolicyError("invalid", "Organization policy selectors must be an object")
    result = {}
    for field in ("host_ids", "project_keys"):
        values = raw.get(field) or []
        if not isinstance(values, list) or len(values) > _MAX_SELECTORS:
            raise OrgPolicyError("invalid", f"Selector {field} must be a bounded list")
        normalized = [str(item).strip() for item in values]
        if any(not item or len(item) > 200 for item in normalized):
            raise OrgPolicyError("invalid", f"Selector {field} entries must be bounded")
        result[field] = sorted(set(normalized))
    return result


def _normalize_policy(raw: Any) -> dict[str, Any]:
    """Mirror the managed-policy shape so org layers share merge semantics."""
    if not isinstance(raw, dict):
        raise OrgPolicyError("invalid", "Organization policy body must be an object")
    try:
        roots_restricted = "allowed_roots" in raw
        allowed_roots = _normalize_roots(raw.get("allowed_roots", []))
        max_mode = str(raw.get("max_command_mode", "full"))
        if max_mode not in _MODE_ORDER:
            raise ValueError("Invalid organization command mode")
        forced_owner = raw.get("forced_execution_owner")
        if forced_owner not in {None, "manager", "work"}:
            raise ValueError("Invalid organization execution owner")
        return {
            "allowed_roots": allowed_roots,
            "roots_restricted": roots_restricted,
            "denied_paths": normalize_path_patterns(raw.get("denied_paths", [])),
            "read_only_paths": normalize_path_patterns(raw.get("read_only_paths", [])),
            "allowed_commands": normalize_command_prefixes(
                raw.get("allowed_commands", [])
            ),
            "denied_commands": normalize_command_prefixes(
                raw.get("denied_commands", [])
            ),
            "max_command_mode": max_mode,
            "manager_access_allowed": bool(raw.get("manager_access_allowed", True)),
            "forced_execution_owner": forced_owner,
        }
    except (ValueError, TypeError) as exc:
        raise OrgPolicyError("invalid", f"Organization policy body is invalid: {exc}") from exc


def _normalize_approvals(raw: Any) -> dict[str, Any]:
    if raw is None:
        return {"offline": "auto_deny", "risk_levels": [], "tools": [], "approvers": []}
    if not isinstance(raw, dict):
        raise OrgPolicyError("invalid", "Organization approvals must be an object")
    offline = str(raw.get("offline", "auto_deny"))
    if offline not in _OFFLINE_BEHAVIORS:
        raise OrgPolicyError("invalid", "Unsupported organization offline behavior")
    risk_levels = raw.get("risk_levels") or []
    tools = raw.get("tools") or []
    if not isinstance(risk_levels, list) or len(risk_levels) > 10:
        raise OrgPolicyError("invalid", "Approval risk levels must be a bounded list")
    if not isinstance(tools, list) or len(tools) > _MAX_LIST_ITEMS:
        raise OrgPolicyError("invalid", "Approval tools must be a bounded list")
    approvers = []
    seen = set()
    for item in (raw.get("approvers") or [])[: _MAX_APPROVERS + 1]:
        if not isinstance(item, dict):
            raise OrgPolicyError("invalid", "Approver entries must be objects")
        approver_id = str(item.get("approver_id") or "").strip()
        if not approver_id or len(approver_id) > 120 or approver_id in seen:
            raise OrgPolicyError("invalid", "Approver ids must be unique and bounded")
        decode_public_key(str(item.get("public_key") or ""))
        seen.add(approver_id)
        approvers.append(
            {"approver_id": approver_id, "public_key": str(item["public_key"]).strip()}
        )
    if len(raw.get("approvers") or []) > _MAX_APPROVERS:
        raise OrgPolicyError("invalid", "Too many organization approvers")
    return {
        "offline": offline,
        "risk_levels": [str(item)[:20] for item in risk_levels],
        "tools": [str(item)[:200] for item in tools],
        "approvers": approvers,
    }

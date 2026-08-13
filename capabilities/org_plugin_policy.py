"""Organization plugin/Hook policy payload: normalization, tightening merge, decisions.

The payload rides inside the task-04 organization envelope (``plugin_policy``
key), so it inherits Ed25519 signature verification, monotonic revisions,
selectors, validity windows, revocation, and application receipts. This module
owns only the payload shape and the deny-first merge semantics:

- Organization layers can only tighten: allow-lists intersect, deny-lists and
  pins union, numeric caps take the minimum, kill-switches OR together.
- A fail-closed layer (invalid/revoked) blocks every organization-governed
  transition instead of trusting a payload that failed verification.
- An expired layer keeps enforcing its last verified payload (fail closed on
  new trust) and its ``audit_expired`` field decides outbox behavior.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from typing import Any

MAX_LIST_ITEMS = 100
MAX_NAME = 120
MAX_REVISION = 200
DEFAULT_HOOK_TIMEOUT_MAX = 600.0
DEFAULT_HOOK_BACKGROUND_CONCURRENCY = 8
COMPONENT_TYPES = ("skills", "apps", "mcp", "hooks")
AUDIT_EXPIRED_BEHAVIORS = ("continue_local", "block_new")


class OrgPluginPolicyError(ValueError):
    """Payload shape violation; wrapped into OrgPolicyError by the envelope."""


def _bounded_strings(raw: Any, field: str, *, maximum: int = MAX_NAME) -> list[str]:
    if raw is None:
        return []
    if not isinstance(raw, list) or len(raw) > MAX_LIST_ITEMS:
        raise OrgPluginPolicyError(f"{field} must be a bounded list")
    result = []
    for item in raw:
        value = str(item).strip()
        if not value or len(value) > maximum:
            raise OrgPluginPolicyError(f"{field} entries must be bounded strings")
        result.append(value)
    return sorted(set(result))


def normalize_plugin_policy(raw: Any) -> dict[str, Any]:
    """Validate and normalize one ``plugin_policy`` payload section."""
    if not isinstance(raw, dict):
        raise OrgPluginPolicyError("Organization plugin policy must be an object")
    pinned: dict[str, dict[str, str]] = {}
    for entry in raw.get("pinned_plugins") or []:
        if not isinstance(entry, dict):
            raise OrgPluginPolicyError("Pinned plugin entries must be objects")
        name = str(entry.get("plugin") or "").strip().casefold()
        revision = str(entry.get("revision") or "").strip()
        integrity = str(entry.get("integrity") or "").strip()
        if not name or len(name) > MAX_NAME:
            raise OrgPluginPolicyError("Pinned plugin names must be bounded")
        if len(revision) > MAX_REVISION or len(integrity) > MAX_REVISION:
            raise OrgPluginPolicyError("Pinned plugin locks must be bounded")
        if not revision and not integrity:
            raise OrgPluginPolicyError("Pinned plugins require a revision or integrity lock")
        if name in pinned and pinned[name] != {"revision": revision, "integrity": integrity}:
            raise OrgPluginPolicyError("Conflicting organization locks for one plugin")
        pinned[name] = {"revision": revision, "integrity": integrity}
    if len(raw.get("pinned_plugins") or []) > MAX_LIST_ITEMS:
        raise OrgPluginPolicyError("Too many pinned plugins")

    timeout_cap = raw.get("hook_timeout_max_seconds")
    if timeout_cap is not None:
        try:
            timeout_cap = float(timeout_cap)
        except (TypeError, ValueError) as exc:
            raise OrgPluginPolicyError("Hook timeout cap must be numeric") from exc
        if not 0 < timeout_cap:
            raise OrgPluginPolicyError("Hook timeout cap must be positive")
        # Organization values can only tighten; looser values clamp to default.
        timeout_cap = min(timeout_cap, DEFAULT_HOOK_TIMEOUT_MAX)
    concurrency_cap = raw.get("hook_background_concurrency_max")
    if concurrency_cap is not None:
        if isinstance(concurrency_cap, bool) or not isinstance(concurrency_cap, int):
            raise OrgPluginPolicyError("Hook concurrency cap must be an integer")
        if concurrency_cap < 1:
            raise OrgPluginPolicyError("Hook concurrency cap must be at least one")
        concurrency_cap = min(concurrency_cap, DEFAULT_HOOK_BACKGROUND_CONCURRENCY)

    components = raw.get("allowed_component_types")
    if components is not None:
        components = _bounded_strings(components, "allowed_component_types")
        unknown = set(components) - set(COMPONENT_TYPES)
        if unknown:
            raise OrgPluginPolicyError("Unknown organization component types")
    audit_expired = str(raw.get("audit_expired") or "continue_local")
    if audit_expired not in AUDIT_EXPIRED_BEHAVIORS:
        raise OrgPluginPolicyError("Unsupported audit_expired behavior")

    return {
        "allowed_publisher_key_ids": _bounded_strings(
            raw.get("allowed_publisher_key_ids"), "allowed_publisher_key_ids"
        ),
        "allowed_plugins": [
            name.casefold()
            for name in _bounded_strings(raw.get("allowed_plugins"), "allowed_plugins")
        ],
        "denied_plugins": [
            name.casefold()
            for name in _bounded_strings(raw.get("denied_plugins"), "denied_plugins")
        ],
        "required_plugins": [
            name.casefold()
            for name in _bounded_strings(raw.get("required_plugins"), "required_plugins")
        ],
        "allowed_sources": _bounded_strings(
            raw.get("allowed_sources"), "allowed_sources", maximum=50
        ),
        "pinned_plugins": pinned,
        "allowed_component_types": components,
        "disable_command_hooks": bool(raw.get("disable_command_hooks", False)),
        "disable_hook_debugger": bool(raw.get("disable_hook_debugger", False)),
        "hook_timeout_max_seconds": timeout_cap,
        "hook_background_concurrency_max": concurrency_cap,
        "audit_expired": audit_expired,
    }


def empty_effective_policy() -> dict[str, Any]:
    return {
        "status": "none",
        "enforced": False,
        "blocked": False,
        "expired_only": False,
        "new_trust_blocked": False,
        "disable_command_hooks": False,
        "disable_hook_debugger": False,
        "hook_timeout_max_seconds": None,
        "hook_background_concurrency_max": None,
        "audit_expired": "continue_local",
        "allowed_publisher_key_ids": None,
        "allowed_plugins": None,
        "denied_plugins": set(),
        "required_plugins": set(),
        "allowed_sources": None,
        "pinned_plugins": {},
        "allowed_component_types": None,
        "orgs": [],
        "token": "",
    }


def merge_plugin_policies(payloads: list[dict[str, Any]]) -> dict[str, Any]:
    """Deny-first merge: every organization layer can only tighten further."""
    merged = {
        "disable_command_hooks": False,
        "disable_hook_debugger": False,
        "hook_timeout_max_seconds": None,
        "hook_background_concurrency_max": None,
        "audit_expired": "continue_local",
        "allowed_publisher_key_ids": None,
        "allowed_plugins": None,
        "denied_plugins": set(),
        "required_plugins": set(),
        "allowed_sources": None,
        "pinned_plugins": {},
        "allowed_component_types": None,
    }

    def intersect(current: set[str] | None, values: list[str]) -> set[str]:
        incoming = set(values)
        return incoming if current is None else current & incoming

    for payload in payloads:
        merged["disable_command_hooks"] |= payload["disable_command_hooks"]
        merged["disable_hook_debugger"] |= payload["disable_hook_debugger"]
        for field in ("hook_timeout_max_seconds", "hook_background_concurrency_max"):
            value = payload[field]
            if value is None:
                continue
            current = merged[field]
            merged[field] = value if current is None else min(current, value)
        if payload["audit_expired"] == "block_new":
            merged["audit_expired"] = "block_new"
        for field in ("allowed_publisher_key_ids", "allowed_plugins", "allowed_sources"):
            values = payload[field]
            if values:
                merged[field] = intersect(merged[field], values)
        if payload["allowed_component_types"] is not None:
            merged["allowed_component_types"] = intersect(
                merged["allowed_component_types"], payload["allowed_component_types"]
            )
        merged["denied_plugins"] |= set(payload["denied_plugins"])
        merged["required_plugins"] |= set(payload["required_plugins"])
        for name, pin in payload["pinned_plugins"].items():
            existing = merged["pinned_plugins"].get(name)
            if existing is not None and existing != pin:
                # Conflicting locks can never be satisfied: pin to an impossible value.
                merged["pinned_plugins"][name] = {
                    "revision": "conflicting-org-locks",
                    "integrity": "conflicting-org-locks",
                }
            else:
                merged["pinned_plugins"][name] = pin
    return merged


def resolve_org_plugin_policy(
    store: Any,
    *,
    host_id: str | None = None,
    project_key: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Combine stored organization layers into one effective plugin policy."""
    layers = store.layers(host_id=host_id, project_key=project_key, now=now)
    effective = empty_effective_policy()
    payloads: list[dict[str, Any]] = []
    saw_active = saw_stale = False
    orgs: list[dict[str, Any]] = []
    for layer in sorted(layers, key=lambda item: item.get("org_id", "")):
        payload = layer.get("plugin_policy")
        status = layer["status"]
        summary = {
            "org_id": layer.get("org_id", ""),
            "status": status,
            "revision": layer.get("revision"),
            "signature": layer.get("signature", "unsigned"),
            "source": layer.get("source"),
            "applied_at": layer.get("applied_at"),
            "has_plugin_policy": payload is not None,
        }
        if payload is not None:
            summary["locks"] = {
                "allowed_publishers": len(payload["allowed_publisher_key_ids"]),
                "allowed_plugins": len(payload["allowed_plugins"]),
                "denied_plugins": len(payload["denied_plugins"]),
                "required_plugins": len(payload["required_plugins"]),
                "allowed_sources": len(payload["allowed_sources"]),
                "pinned_plugins": len(payload["pinned_plugins"]),
                "allowed_component_types": payload["allowed_component_types"],
                "disable_command_hooks": payload["disable_command_hooks"],
                "disable_hook_debugger": payload["disable_hook_debugger"],
                "hook_timeout_max_seconds": payload["hook_timeout_max_seconds"],
                "hook_background_concurrency_max": (
                    payload["hook_background_concurrency_max"]
                ),
                "audit_expired": payload["audit_expired"],
            }
        orgs.append(summary)
        if payload is None:
            if status == "invalid_blocked":
                # Stored envelope no longer verifies: fail closed on new trust.
                effective["blocked"] = True
            continue
        if status == "active":
            saw_active = True
            payloads.append(payload)
        elif status in {"expired_blocked", "revoked_blocked"}:
            # Fail closed on expiry/revocation: the last verified payload keeps
            # enforcing, but no new trust may be established under it.
            saw_stale = True
            payloads.append(payload)
        elif status == "invalid_blocked":
            # Content failed re-verification: never enforce untrusted bytes,
            # but block every organization-governed transition.
            effective["blocked"] = True
    effective["orgs"] = orgs
    if not payloads and not effective["blocked"]:
        return effective
    merged = merge_plugin_policies(payloads)
    effective.update(merged)
    effective["enforced"] = bool(payloads)
    effective["expired_only"] = saw_stale and not saw_active
    effective["new_trust_blocked"] = effective["blocked"] or effective["expired_only"]
    effective["status"] = (
        "blocked" if effective["blocked"] else ("active" if payloads else "none")
    )
    token_material = [
        {
            "org_id": summary["org_id"],
            "status": summary["status"],
            "revision": summary["revision"],
        }
        for summary in orgs
    ]
    effective["token"] = hashlib.sha256(
        json.dumps(token_material, sort_keys=True).encode()
    ).hexdigest()[:16]
    return effective


def plugin_org_decision(
    policy: dict[str, Any], plugin: dict[str, Any]
) -> tuple[bool, str | None]:
    """Return (allowed, stable reason) for one discovered plugin.

    ``blocked`` (unverifiable stored envelope) is enforced at the trust/enable
    transition boundary, not retroactively against already-verified trust.
    """
    if not policy["enforced"]:
        return True, None
    name = str(plugin.get("name") or "").casefold()
    if name in policy["denied_plugins"]:
        return False, "org_plugin_denied"
    allowed_plugins = policy["allowed_plugins"]
    if allowed_plugins is not None and name not in allowed_plugins:
        return False, "org_plugin_not_allowed"
    receipt = plugin.get("source_receipt") or {}
    source_type = str(receipt.get("source_type") or plugin.get("source") or "")
    allowed_sources = policy["allowed_sources"]
    if allowed_sources is not None and source_type not in allowed_sources:
        return False, "org_source_not_allowed"
    publishers = policy["allowed_publisher_key_ids"]
    if publishers is not None and (
        plugin.get("signature_status") != "verified"
        or plugin.get("signature_key_id") not in publishers
    ):
        return False, "org_publisher_not_allowed"
    pin = policy["pinned_plugins"].get(name)
    if pin is not None:
        if pin["revision"] and receipt.get("resolved_revision") != pin["revision"]:
            return False, "org_pin_mismatch"
        if pin["integrity"] and receipt.get("integrity") != pin["integrity"]:
            return False, "org_pin_mismatch"
    components = policy["allowed_component_types"]
    if components is not None:
        declared = set()
        if plugin.get("skills_path"):
            declared.add("skills")
        if plugin.get("apps_declared"):
            declared.add("apps")
        if plugin.get("mcp_declared"):
            declared.add("mcp")
        if declared - set(components):
            return False, "org_component_denied"
    return True, None


def org_policy_mobile_projection(policy: dict[str, Any]) -> dict[str, Any]:
    """Cross-host projection whitelist: statuses, flags, and counts only."""
    return {
        "status": policy["status"],
        "enforced": policy["enforced"],
        "new_trust_blocked": policy["new_trust_blocked"],
        "disable_command_hooks": policy["disable_command_hooks"],
        "disable_hook_debugger": policy["disable_hook_debugger"],
        "audit_expired": policy["audit_expired"],
        "orgs": [
            {
                "org_id": summary["org_id"],
                "status": summary["status"],
                "revision": summary["revision"],
                "has_plugin_policy": summary["has_plugin_policy"],
            }
            for summary in policy["orgs"]
        ],
    }

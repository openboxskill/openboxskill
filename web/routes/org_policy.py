"""Organization policy distribution and organization approval routes.

The organization layer is import/refresh-only: the server deliberately exposes
no endpoint that edits tightening content, so regular users can view and
refresh but never rewrite organization policy.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException

from capabilities.org_approvals import OrgApprovalError
from capabilities.org_policy import LocalFileTransport, OrgPolicyError
from capabilities.org_remote import RemoteAuditTransport
from web.dependencies import AppServices
from web.schemas import (
    OrgApprovalResponseRequest,
    OrgPolicyImportRequest,
    OrgPolicyKeyRequest,
)

_RESPONSE_ERROR_STATUS = {
    "unknown_request": 404,
    "expired": 410,
    "already_resolved": 409,
    "replay": 409,
    "binding_mismatch": 409,
    "unknown_approver": 403,
    "bad_signature": 403,
}


def create_org_policy_router(services: AppServices) -> APIRouter:
    router = APIRouter()
    manager = services.capability_manager
    store = manager.org_policy_store
    approvals = manager.org_approvals

    @router.get("/api/org-policy")
    def org_policy_status() -> dict[str, Any]:
        """Read-only view: source, revision, signature, validity, tightening."""
        effective = manager.effective_permission_policy()
        return {
            "org_policy": effective["org_policy"],
            "keys": store.keys(),
            "receipts": store.events(limit=20),
            "storage": str(store.database),
            "host_id": manager.org_host_id,
            "editable": False,
        }

    @router.post("/api/org-policy/import")
    def import_org_policy(payload: OrgPolicyImportRequest) -> dict[str, Any]:
        if payload.envelope is not None:
            envelope = payload.envelope
            source = "api"
        elif payload.path:
            transport = LocalFileTransport(
                payload.path,
                allowed_root=manager.runtime_workspace,
            )
            try:
                envelope = transport.fetch_envelope()
            except OrgPolicyError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            source = "local_file"
        else:
            raise HTTPException(status_code=422, detail="path or envelope is required")
        result = store.import_envelope(envelope, source=source)
        if result["status"] == "rejected":
            raise HTTPException(status_code=403, detail=result)
        manager.hook_manager.invalidate()
        return result

    @router.post("/api/org-policy/refresh")
    def refresh_org_policy() -> dict[str, Any]:
        """Re-verify stored packages against current trust and wall-clock time."""
        results = store.refresh()
        manager.hook_manager.invalidate()
        effective = manager.effective_permission_policy()
        return {"results": results, "org_policy": effective["org_policy"]}

    @router.get("/api/org-policy/plugins")
    def org_plugin_policy_view() -> dict[str, Any]:
        """Read-only org plugin/Hook locks, effective capabilities, audit sync."""
        return manager.org_capability_view()

    @router.post("/api/org-policy/audit/sync")
    def sync_org_audit() -> dict[str, Any]:
        """Collect local value-free audit facts and attempt outbox delivery."""
        return manager.org_audit.sync()

    @router.get("/api/org-policy/remote")
    def org_remote_status() -> dict[str, Any]:
        """Read-only remote connector status; never mutates connector state."""
        transport = manager.org_audit.transport
        return {
            "enabled": bool(services.settings.org_remote_enabled),
            "transport": (
                transport.status()
                if isinstance(transport, RemoteAuditTransport)
                else None
            ),
            "editable": False,
        }

    @router.post("/api/org-policy/keys")
    def add_org_key(payload: OrgPolicyKeyRequest) -> dict[str, Any]:
        try:
            return store.add_key(
                payload.org_id, payload.public_key, label=payload.label
            )
        except OrgPolicyError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.delete("/api/org-policy/keys/{org_id}")
    def revoke_org_key(org_id: str) -> dict[str, Any]:
        try:
            result = store.revoke_key(org_id)
        except KeyError as exc:
            raise HTTPException(
                status_code=404, detail="Organization key not found"
            ) from exc
        manager.hook_manager.invalidate()
        return result

    @router.get("/api/org-approvals")
    def list_org_approvals() -> dict[str, Any]:
        """Pending value-free requests; expired ones are reaped first."""
        approvals.recover()
        items = approvals.pending()
        return {
            "items": items,
            "count": len(items),
            "offline_behavior": approvals.offline_behavior(
                host_id=manager.org_host_id
            ),
        }

    @router.post("/api/org-approvals/{request_id}/response")
    def respond_org_approval(
        request_id: str,
        payload: OrgApprovalResponseRequest,
    ) -> dict[str, Any]:
        try:
            return approvals.submit_response(
                request_id,
                payload.envelope,
                host_id=manager.org_host_id,
            )
        except OrgApprovalError as exc:
            status = _RESPONSE_ERROR_STATUS.get(exc.reason, 422)
            raise HTTPException(
                status_code=status,
                detail={"reason": exc.reason, "message": str(exc)},
            ) from exc

    return router

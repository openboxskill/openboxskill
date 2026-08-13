"""Thread-safe, fail-closed approval broker for risky tool calls."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, replace
from typing import Any, Literal

from core.safety.approval_store import ApprovalStatus, ApprovalStore
from core.safety.trust import REDACTED, is_secret_key, redact_data, redact_text

ApprovalDecision = Literal["approved", "denied", "timeout", "cancelled"]
ApprovalMode = Literal["gate", "auto_deny"]
ApprovalNotifier = Callable[[dict[str, Any]], None]
ApprovalResolution = Literal[
    "resolved",
    "unchanged",
    "conflict",
    "not_found",
    "ended",
]

_PREVIEW_VALUE_LIMIT = 200


@dataclass(frozen=True, slots=True)
class ApprovalRequest:
    """The bounded, serializable facts shown to an approving user."""

    approval_id: str
    run_id: str
    tool_call_id: str
    tool_name: str
    risk_level: str
    summary: str
    arguments_preview: dict[str, str]
    created_at: float
    expires_at: float
    kind: str = "risk"
    thread_id: str = ""


@dataclass(slots=True)
class _PendingApproval:
    request: ApprovalRequest
    event: threading.Event
    decision: ApprovalDecision | None = None
    resolved_at: float | None = None


def make_arguments_preview(arguments: Mapping[str, Any]) -> dict[str, str]:
    """Return redacted string previews without retaining the original values."""
    preview: dict[str, str] = {}
    for key, value in arguments.items():
        name = str(key)
        redacted = (
            REDACTED
            if is_secret_key(name)
            else redact_data(value)
        )
        preview[name] = str(redacted)[:_PREVIEW_VALUE_LIMIT]
    return preview


def redact_sensitive_text(text: str) -> str:
    """Apply the shared persistence-boundary redactor."""
    return redact_text(text)


class ApprovalBroker:
    """Coordinate in-process approval decisions without persisting arguments."""

    def __init__(
        self,
        *,
        timeout_seconds: float = 120.0,
        mode: ApprovalMode = "gate",
        store: ApprovalStore | None = None,
        org_gate: Any | None = None,
    ) -> None:
        if timeout_seconds <= 0:
            raise ValueError("approval timeout must be positive")
        if mode not in {"gate", "auto_deny"}:
            raise ValueError(f"Unsupported approval mode: {mode}")
        self.timeout_seconds = timeout_seconds
        self.mode = mode
        self.store = store
        self.org_gate = org_gate
        self._lock = threading.Lock()
        self._records: dict[str, _PendingApproval] = {}
        self._closed = False

    def request(
        self,
        request: ApprovalRequest,
        *,
        notify: ApprovalNotifier | None = None,
        timeout_seconds: float | None = None,
    ) -> ApprovalDecision:
        """Wait for the first decision, using timeout as a denial."""
        timeout = self.timeout_seconds if timeout_seconds is None else timeout_seconds
        if timeout <= 0:
            raise ValueError("approval timeout must be positive")

        created = False
        with self._lock:
            record = self._records.get(request.approval_id)
            if record is not None and record.request != request:
                return "denied"
            if record is None:
                stored_request = replace(
                    request,
                    arguments_preview=dict(request.arguments_preview),
                )
                record = _PendingApproval(
                    request=stored_request,
                    event=threading.Event(),
                )
                self._records[request.approval_id] = record
                created = True
                if self.store is not None:
                    self.store.record_pending(stored_request)
            if self._closed:
                self._finish_locked(record, "cancelled")
            elif self.mode == "auto_deny":
                self._finish_locked(record, "denied")
            existing_decision = record.decision

        if created:
            self._notify(notify, self._required_event(record.request, timeout))
        if existing_decision is not None:
            return existing_decision

        record.event.wait(timeout)
        with self._lock:
            if record.decision is None:
                self._finish_locked(record, "timeout")
            return record.decision or "timeout"

    def resolve(self, approval_id: str, approved: bool) -> bool:
        """Resolve a known request once; repeated decisions are idempotent."""
        with self._lock:
            record = self._records.get(approval_id)
            if record is None:
                return False
            if record.decision is None:
                self._finish_locked(
                    record,
                    "approved" if approved else "denied",
                )
            return True

    def resolve_for_run(
        self,
        approval_id: str,
        run_id: str,
        approved: bool,
    ) -> ApprovalResolution:
        """Resolve with ownership and conflict semantics for HTTP callers."""
        desired: ApprovalDecision = "approved" if approved else "denied"
        with self._lock:
            record = self._records.get(approval_id)
            if record is None or record.request.run_id != run_id:
                return "not_found"
            if record.decision is None:
                self._finish_locked(record, desired)
                return "resolved"
            if record.decision == desired:
                return "unchanged"
            if record.decision in {"approved", "denied"}:
                return "conflict"
            return "ended"

    def cancel_run(self, run_id: str) -> int:
        """Cancel and wake every pending approval belonging to one run."""
        with self._lock:
            records = [
                record
                for record in self._records.values()
                if record.request.run_id == run_id and record.decision is None
            ]
            for record in records:
                self._finish_locked(record, "cancelled")
            return len(records)

    def pending(self, run_id: str | None = None) -> list[ApprovalRequest]:
        """Return pending requests in creation order."""
        with self._lock:
            return [
                replace(
                    record.request,
                    arguments_preview=dict(record.request.arguments_preview),
                )
                for record in self._records.values()
                if record.decision is None
                and (run_id is None or record.request.run_id == run_id)
            ]

    def prune(self, older_than_seconds: float = 300.0) -> int:
        """Forget resolved records older than the requested retention window."""
        if older_than_seconds < 0:
            raise ValueError("retention must not be negative")
        cutoff = time.time() - older_than_seconds
        with self._lock:
            expired = [
                approval_id
                for approval_id, record in self._records.items()
                if record.resolved_at is not None and record.resolved_at <= cutoff
            ]
            for approval_id in expired:
                del self._records[approval_id]
            return len(expired)

    def shutdown(self) -> int:
        """Interrupt and wake callers so stale approvals cannot be reused."""
        with self._lock:
            self._closed = True
            records = [
                record
                for record in self._records.values()
                if record.decision is None
            ]
            for record in records:
                self._finish_locked(record, "cancelled", durable_status="interrupted")
            return len(records)

    def _finish_locked(
        self,
        record: _PendingApproval,
        decision: ApprovalDecision,
        *,
        durable_status: ApprovalStatus | None = None,
    ) -> None:
        if record.decision is not None:
            return
        record.decision = decision
        record.resolved_at = time.time()
        if self.store is not None:
            self.store.set_status(
                record.request.approval_id,
                durable_status or decision,
                expected=("pending",),
            )
        record.event.set()

    @staticmethod
    def _required_event(
        request: ApprovalRequest,
        timeout_seconds: float,
    ) -> dict[str, Any]:
        return {
            "type": "approval_required",
            **asdict(request),
            "tool": request.tool_name,
            "timeout_seconds": timeout_seconds,
        }

    @staticmethod
    def _notify(
        notify: ApprovalNotifier | None,
        event: dict[str, Any],
    ) -> None:
        if notify is None:
            return
        try:
            notify(event)
        except Exception:  # noqa: BLE001 - observers cannot bypass the gate
            return

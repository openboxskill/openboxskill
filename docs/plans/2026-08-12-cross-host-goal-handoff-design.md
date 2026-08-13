# Cross-host Goal and recoverable-run handoff design

## Decision

Bigbox transfers a semantic continuation boundary, not a LangGraph checkpoint. Raw checkpoint
cloning is rejected because channel values, pending writes, code versions, tools, credentials,
approvals, and filesystem state belong to the source host. A Goal-only copy is also rejected:
it loses conversation context and permits source and destination continuation workers to make
concurrent progress.

The handoff is therefore a composite bundle: the existing portable Session content bundle,
the unfinished Goal contract, safe evidence receipts, and a checkpoint descriptor that says
whether the source had recoverable work and at which public node boundary it stopped. No
checkpoint bytes, run IDs, approval data, tool output, task permissions, leases, absolute paths,
or continuation counters cross hosts.

## Source ownership transfer

Preparing a Goal handoff acquires the task's normal queue ownership. A live or queued run is
rejected. A recoverable checkpoint is allowed because the export explicitly records
`semantic_restart`; it is never described as node-level resume. Bigbox snapshots the Session
and Goal, persists the exact export receipt, clears any continuation lease, and pauses an active
source Goal in one Goal-store transaction. Repeating the request at the same Goal and Session
revision returns the same bundle. Editing or resuming the source Goal creates a new revision and
therefore a new transfer.

## Target import and recovery

The target verifies both bundle schemas, byte limits, hashes, Goal revision, project-relative
fields, and the existing explicit foreign-project binding. It derives the destination task ID
from the nested Session transfer, imports the task in Plan mode with empty task permissions,
and stages the Goal bundle inside the authoritative Session JSON before touching Goal SQLite.
The Goal is then created in `paused` state with source provenance and the stage is marked
complete.

This ordering is a durable outbox pattern. If the process stops after Session staging, startup
finds the pending record, idempotently creates the paused Goal, and completes the Session marker.
If the exact Goal transfer already exists, retry returns it. An unrelated unfinished Goal or
destination identity fails closed and leaves an explicit conflict marker instead of overwriting.
Conflicts are not retried at startup: the user may clear the existing Goal and explicitly submit
the bundle again, or discard the conflict to erase the retained staged bundle. Normal startup
uses the Session summary index and opens only pending documents rather than parsing every task.

## Mobile protocol

The encrypted connector exposes Goal detail/create/update plus confirmed handoff export/import.
Goal projections omit leases, continuation run IDs, raw evidence payloads, checkpoints, and local
paths. Import does not automatically resume; the user must inspect the target task and explicitly
resume it. Normal Plan/Build, project binding, permission, and unattended-approval rules remain
authoritative after resume.

The desktop JSON import flow handles a missing foreign-project mapping by presenting every local
portable-key candidate in a selection dialog. It creates a binding only after a candidate click;
one candidate is still not silently selected.

## Verification

Tests cover source pausing, idempotent re-export, recoverable semantic descriptors, raw-state
exclusion, tampering, explicit project binding, target Plan/paused state, idempotent import,
cross-store interruption recovery after restart, conflicting Goal rejection, connector
allowlists, and the complete repository regression suite.

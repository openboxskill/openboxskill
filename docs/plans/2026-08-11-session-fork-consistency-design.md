# Session fork consistency design

## Problem

The fork endpoint checked the source queue and then copied the Session in a separate
operation. A chat or background run could claim the source between those steps, so the
fork could capture messages and state from a different boundary than the active run.
The endpoint also allowed a source with a recoverable checkpoint even though checkpoints
are deliberately not copied to a new task. That produced a complete-looking conversation
with missing execution state.

## Contract

- A fork is an idle, point-in-time Session and Goal snapshot, not a clone of an active or
  recoverable execution.
- Reserve source and destination task identities through the same MessageQueue ownership
  protocol used by chat, Goal, automation, and deletion.
- Hold a request lease on the current runtime generation while checking checkpoints and
  copying Session/Goal state, so a concurrent model configuration switch cannot close it.
- Claim identities in stable lexical order so simultaneous cross-forks cannot deadlock.
- Reject active, queued, or recoverable sources before writing the destination.
- Reserve the destination so a concurrent first chat cannot create or overwrite it.
- Release ownership through the normal FIFO drain path so messages arriving during the
  short snapshot are processed after the fork boundary.
- Keep cross-store ownership, checkpoint, Session, and Goal coordination in
  `core/session_lifecycle.py`; the HTTP route only maps domain outcomes to status codes.

## Verification

- Existing idle forks still copy messages, state, summary, collaboration mode, task
  permissions, project context, parent provenance, and unfinished Goal.
- Busy and colliding requests remain rejected.
- A recoverable source leaves no partial destination.
- A live destination blocks the fork and the already-claimed source is released.
- A user message arriving inside the reserved snapshot window is excluded from the fork
  and delivered through the normal FIFO handler immediately after ownership is released.

## Archive mutation boundary

Archive and restore change whether a task can be selected for execution or permanent
deletion. Their old separate idle check and Session write allowed a run claim between the
two operations. Archive-state changes now execute through `MessageQueue.mutate_if_idle`,
which checks active ownership and queued input under the same lock as the short metadata
write. Rename and pin remain available during a run because they do not change execution
eligibility.

## Permanent deletion runtime boundary

Permanent deletion already reserved the task identity, but it previously read the current
runtime without a generation lease. A concurrent model configuration switch could close
that runtime while checkpoint erasure was awaiting I/O. The cross-store deletion workflow
now lives beside fork coordination in `core/session_lifecycle.py` and uses the runtime
already pinned by the HTTP request middleware from validation through tombstoning. Direct
non-HTTP callers acquire and release their own lease. This avoids duplicate lease work
while preserving generation safety on every success or failure path.

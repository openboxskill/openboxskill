# Automations, worktrees, and traceable subagents

## Runtime boundaries

- Scheduled runs enter the same `AgentGraph` path as interactive tasks.
- A scheduler uses `auto_deny` approval mode, so absence of a user cannot turn a
  pending approval into permission.
- One stable execution ID survives bounded retries and is reused by checkpoints,
  the action ledger, and an optional worktree binding.
- The scheduler, worktree manager, and their SQLite stores are application
  lifecycle resources and close during bounded shutdown.

## Automation durability

- Schedules persist timezone, next occurrence, enabled state, target thread,
  project context, retry state, runs, and notifications.
- Due work is claimed atomically. A restart converts abandoned running work into
  recoverable state instead of silently declaring success.
- Manual and scheduled execution share history and notification semantics.

## Git isolation

- Only authorized Git repositories can create managed worktrees.
- Every worktree lives strictly under the configured managed root and has a
  durable owner, execution ID, branch, base ref, and status.
- Cleanup uses Git's worktree command, rejects dirty copies, and never recursively
  deletes a computed path.
- A copy removed outside Bigbox becomes `missing`; listing continues and the old
  execution identity cannot accidentally create a second copy.

## Child-agent traceability

- Explicit independent deliverables receive durable child IDs tied to a parent
  run and thread.
- Each child records agent type, request, inherited authority snapshot, lifecycle,
  bounded parent-to-child and child-to-parent messages, result, and verification.
- Restart turns `running` children into `interrupted`; it never fabricates a
  completed result.
- Independent children execute through a bounded semaphore. They share only the
  parent's approval broker and immutable task context; result state, retries,
  lifecycle messages, and evidence remain child-owned before ordered synthesis.

## Evidence

- Store-level tests cover persistence, idempotent identity, lifecycle, messages,
  interruption recovery, dirty cleanup refusal, and missing-worktree recovery.
- Graph tests prove that real decomposed runs create and finish durable children.
- Web route-contract and automation integration tests prove these are reachable
  runtime paths rather than UI-only controls.

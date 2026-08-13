# ADR-0003: Codex-compatible capability kernel

## Status

Accepted incrementally for Bigbox v0.9.

## Context

Bigbox already has project-scoped chats, multiple agents, bounded context,
runtime approvals, checkpoints, an action ledger, and durable JSON/JSONL session
facts. Those pieces do not yet form the same product contract as Codex. In
particular, project instructions, long-running goals, scheduled tasks, isolated
Git worktrees, and traceable subagents need shared lifecycle and authority
rules. Implementing each as an unrelated UI feature would create conflicting
state and unprovable completion claims.

## Decision

Build one compatibility kernel around five durable concepts:

1. `ProjectScope`: authorized root, current directory, selected files, project
   instructions, and instruction provenance.
2. `Task`: the authoritative conversation plus title, pin/archive state, fork
   lineage, attachments, project scope, and execution history.
3. `Goal`: a state machine owned by one task with explicit success criteria,
   continuation policy, budget, and `active`, `complete`, or `blocked` terminal
   semantics.
4. `Execution`: one recoverable run with a ToolGrant, checkpoints, approvals,
   action receipts, worktree binding, and evidence.
5. `Capability`: a declared Skill, MCP server, plugin, browser/computer surface,
   or local tool with health, risk, and permission metadata.

JSON/JSONL remains authoritative for conversations and task audit. SQLite may
index goals, schedules, action receipts, and run state, but derived indexes do
not replace the source facts. MemPalace remains a degradable recall sidecar.

### Project instruction rules

- Load at most one instruction file per directory, preferring
  `AGENTS.override.md` over `AGENTS.md`.
- Apply global instructions first, then repository root to current directory;
  the nearest instruction is the most specific.
- Bound individual and total bytes, cache by modification signature, and expose
  every effective source in context diagnostics.
- A symlinked project instruction that resolves outside the selected project is
  ignored. The explicitly configured global instruction directory is its own
  boundary.
- Instructions are model context, never authorization. They cannot add tools,
  widen roots, skip approval, change a ToolGrant, or turn an unsupported claim
  into evidence.

### Lifecycle rules

- A Task owns conversation identity. Forking copies a bounded snapshot and
  records lineage; it does not share mutable message state.
- A Goal never becomes complete because a token/time budget ended. Completion
  requires its success criteria and evidence; blocked requires a stable,
  user-visible impasse.
- A scheduled task creates or resumes a Task through the same execution path as
  an interactive request. It cannot bypass permissions because it is automated.
- A worktree is bound to an Execution or Task by durable metadata. Deletion is
  allowed only after resolving and proving that the target is the owned
  worktree, never the repository root.
- A subagent receives an explicit scope and returns structured evidence. Its
  authority is no broader than the parent run's grant.

## Failure modes

- Missing or unreadable project instructions degrade to an empty rule layer and
  record no fabricated source.
- Oversized instructions are truncated deterministically and marked as such.
- Goal or scheduler recovery reuses durable run IDs and action receipts; unknown
  side effects are reconciled, not blindly replayed.
- Worktree creation failure leaves the original checkout untouched and the task
  visibly blocked or running without isolation only when policy permits.
- Plugin, MCP, browser, notification, or memory outages do not corrupt the task
  log. Required unavailable capabilities block the goal; optional ones degrade.

## Non-functional requirements

- Project instruction discovery is bounded by directory depth, 16 files, 32 KiB
  per file, and 64 KiB total before token budgeting.
- Instruction reads use modification-time/size caching and never scan the whole
  repository.
- Every state-changing action remains tied to approval and an Action Receipt.
- Restart recovery is deterministic and does not duplicate completed external
  side effects.
- Existing sessions and checkpoints remain readable without destructive
  migration.

## Consequences

The compatibility work proceeds as vertical slices through the same kernel,
starting with project instructions, then Goal, scheduler, worktree, and
subagents. This adds explicit state models and migrations, but prevents UI-only
features from bypassing the trusted execution boundary.

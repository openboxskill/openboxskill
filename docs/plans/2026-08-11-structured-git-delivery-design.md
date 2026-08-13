# Structured Git delivery for managed worktrees

## Decision

Git delivery is implemented as a typed layer on `WorktreeManager`, not as free-form
shell text. Every mutating operation must resolve an active Bigbox-owned worktree,
remain inside that exact checkout, and append a durable action record.

## Operations

- `status` returns branch, HEAD, upstream, ahead/behind counts, and parsed file
  states.
- `diff` returns a bounded patch and stat for either working-tree or staged changes.
- `stage` and `unstage` accept explicit repository-relative paths only. Empty path
  lists and path traversal are rejected.
- `commit` requires staged changes and creates a normal non-amend commit.
- `push` never force-pushes. It accepts a validated remote name and pushes only the
  managed branch, setting upstream when requested.
- `pull-request` uses the installed GitHub CLI only for a GitHub remote. It accepts
  bounded title/body/base values and never supplies or persists credentials.

## Permission boundary

Status and diff are read-only. Stage and unstage are local write operations. Commit
is a durable repository mutation. Push and pull-request creation are external side
effects and must always pass the runtime approval layer when called by an Agent.
A direct Web button is an explicit user action, but still receives structured error
and audit semantics.

## Audit and recovery

Mutations are recorded in SQLite with action ID, worktree ID, kind, bounded public
arguments, status, result summary, error type, and timestamps. Secrets, environment
values, patch contents, and commit bodies are not stored. Interrupted `running`
actions become `interrupted` when the manager opens after a restart.

## Rejected alternatives

- Expanding controlled command mode to arbitrary Git writes would weaken argument
  validation and make action-specific approvals impossible.
- Requiring a GitHub plugin would make local stage/commit/push unavailable even
  though Git already provides those capabilities.
- Automatically force-pushing or deleting branches is outside the requested safe
  delivery semantics.

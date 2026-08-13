# Cross-host Session handoff design

## Boundary

Session JSON remains the authoritative local task state and is never copied to another host.
A handoff is a new content snapshot, not checkpoint migration. It includes at most 200 public
user/assistant messages, the title, source Plan/Build mode, source revision, and a path-free
project reference. It excludes summaries, Goal state, approvals, checkpoints, tool results,
execution traces, queued messages, automations, worktree ownership, task permissions, and all
absolute paths.

## Export

Export acquires the same per-task ownership boundary used by fork/delete. Active or queued
tasks and tasks with recoverable checkpoints are rejected. The project context is normalized
through the current catalog and must have a Git portable key owned by the local host. Canonical
JSON hashing produces a source revision, deterministic transfer ID, and integrity digest.

## Import

The target verifies the exact schema, size limits, identifiers, relative paths, message limits,
and integrity digest before mutation. The foreign `(host_id, project_id, portable_key)` must
already have an explicit local binding. Bigbox derives the destination task ID from the
transfer ID, reserves it, and performs one atomic Session write. A retry with the same transfer
and revision returns the existing task; any unrelated destination content is a conflict.

Imported tasks always start in Plan mode with the empty task-permission overlay. The source
mode is retained only as provenance. The local normalized project context replaces the foreign
path, and no Goal/checkpoint/approval/automation state is synthesized.

## Connector

The encrypted mobile protocol exposes `task_handoff_export` and `task_handoff_import`. It
reuses the Web endpoints and returns the same path-free task projection as other mobile task
operations. Transport encryption protects relay traffic; the content digest detects corruption
but is not treated as a substitute for the existing authenticated connector or explicit project
binding.

## Verification

Tests cover field exclusion, path traversal, integrity tampering, missing binding, two-host
binding/import, forced Plan mode, empty permissions, deterministic idempotent retry, collision
failure, route contracts, and connector projection.

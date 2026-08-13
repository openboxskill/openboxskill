# Project-scoped memory and explicit management design

## Decision

Keep Bigbox's local conversation JSONL as the authoritative record and treat MemPalace as
a derived semantic sidecar. Add append-only management events rather than rewriting or
silently deleting audit history. This preserves recovery and provenance while allowing
the context engine to stop recalling a forgotten item immediately.

Alternatives considered:

1. Delete or rewrite JSONL lines. Simple, but destroys audit evidence and is unsafe if a
   write is interrupted.
2. Make MemPalace authoritative. Better semantic operations, but violates the current
   failure-isolation boundary and makes normal execution depend on the sidecar.
3. Recommended: immutable records plus append-only `forget`/`restore` events, with local
   filtering before context assembly and best-effort derived-sidecar propagation.

## Data contract

Every new conversation record receives a random stable `memory_id`, `scope` (`global` or
`project`), a normalized `project_id`, and a display-only canonical `project_path` when a
project is active. Legacy records receive a deterministic ID derived from their canonical
JSON and migrate logically as global records without rewriting the source file.

`memory_events.jsonl` stores `event_id`, `memory_id`, action, timestamp, reason, and actor.
The latest event determines whether an item is active or forgotten. Restore is another
append, never deletion. API responses expose provenance and derived-sidecar erasure state,
but never raw secrets or hidden model context.

## Recall behavior

The context engine derives a project ID from `source_project_path` (for worktrees) or
`project_path`. A project task may recall global items plus items from the same project;
it must exclude other projects. A task without a project receives global items only.
Forgotten items are excluded before token budgeting.

Local lexical recall is always available and authoritative. MemPalace results are merged
only when their scope is compatible; legacy unscoped sidecar records are treated as global.
Agent identity remains request provenance, not a MemPalace room filter.

## Management surface

Provide paginated list/detail, forget, and restore endpoints for conversation memories,
plus list/delete endpoints for curated knowledge. The UI shows scope, source project,
timestamp, status, and a bounded preview. Forget requires an explicit user action and
immediately affects future context. Curated knowledge deletion remains a separate explicit
operation because it removes the authoritative Markdown file.

## Failure and verification

Malformed historical JSONL lines are skipped and reported in diagnostics. Event appends
are locked, flushed, and fsynced. Sidecar failures never undo the local event. Tests cover
legacy IDs, project isolation, global inheritance, forget/restore, restart recovery,
malformed records, secret redaction, pagination, API authorization, and context assembly.

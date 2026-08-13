# Project guidance editor design

## Boundary

The editor changes only `AGENTS.md` and `AGENTS.override.md` inside an authorized project
directory. Global Codex rules remain visible but read-only. Project discovery and directory
resolution use the existing `ProjectCatalog`, including resolved-path containment checks;
existing rule-file symlinks are rejected.

## Reviewed write protocol

The client first reads the exact raw file and its SHA-256 revision. Preview normalizes line
endings, enforces the runtime 32 KiB file limit, computes a unified diff, and issues a bounded
in-memory one-time token bound to thread, target, base revision, and proposed content hash.
Apply must present the same tuple and explicit confirmation. The current file revision is
checked again under the editor lock immediately before same-directory atomic replacement.
This prevents both skipped review and lost updates.

## Authority and lifecycle

Preview is read-only. Apply is rejected for Plan mode and for active, queued, or recoverable
tasks. The concrete absolute target is checked as `write_workspace_file` by the existing task
permission overlay and global permission guard. Worktree source-to-active aliases are retained.
No endpoint trusts a client-supplied mode or permission result.

On success the shared runtime loader cache is explicitly invalidated. A content-free SQLite
receipt records thread, project, target, timestamp, and before/after hashes. Rule text is not
copied into the audit database.

## Local version recovery

Successful before/after contents are stored in a separate local version table, deduplicated
by target and content hash and pruned to the latest 100 versions per target. History list
responses contain metadata only. Reading one selected version returns its bounded content,
but restoration is deliberately not a special write operation: the UI loads that content
into the normal editor, then requires a new diff token, current base revision, explicit
confirmation, and the same mode, idle, and permission checks.

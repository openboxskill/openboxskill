# Durable task sidebar ordering

## Problem and alternatives

The desktop can show task rows but has no durable ordering contract. Moving DOM nodes or
writing an array to `localStorage` would look correct in one window while immediately
diverging after refresh, pagination, mobile activity, or another desktop window. Keeping
the order only in the discardable summary SQLite database would also invert Bigbox's
authority boundary: Session JSON is the source of truth and the index must remain rebuildable.

Three approaches were considered. A browser-only order is rejected because it is neither
cross-window nor cross-device. A separate authoritative ordering database is rejected because
it creates a second task-state owner. Fractional ranks stored per task reduce writes but require
complex rank compaction and behave ambiguously when previously unranked tasks receive activity.

The selected design stores an integer `sidebar_order` in each authoritative Session's metadata.
A reorder request describes the moved task and exactly one neighboring anchor (`before` or
`after`). The server loads the complete lane, applies the relative move, and assigns dense ranks.
The client never submits a partial ordered array, so pagination cannot accidentally omit or
discard tasks.

## Lane and ordering semantics

A lane is `(project identity, archived, pinned)`. Project identity prefers the opaque project ID,
then the normalized local project path, then the mobile/personal bucket. A move across lane
boundaries is rejected; drag-and-drop does not silently change project, archive, or pin state.

Within a lane, tasks without an explicit rank appear first by recent activity. This lets newly
created tasks remain visible. Ranked tasks follow in ascending rank order. The first manual move
materializes ranks for the complete lane, after which the order is stable across task updates,
pagination, restart, and summary-index rebuild. Changing pin or archive state clears the old rank
because the task has entered another lane.

## Crash and concurrency behavior

`SessionStore` serializes reorder and metadata writes with its existing process lock. Before
rewriting any Session, it atomically writes a content-free reorder journal containing only task
IDs and target integer ranks. Each Session is then replaced atomically and its derived summary
updated. The journal is removed only after every target has been applied. Startup replays a
remaining journal before accepting requests, making a process crash between files recoverable.

Concurrent drag requests are interpreted against the latest server order and relative to the
current anchor. Missing, deleted, self, cross-lane, or ambiguous anchors fail without mutation.
The reorder operation preserves messages, state, activity timestamps, permissions, and Goal
data. A derived-index failure cannot invalidate the authoritative reorder and is repaired by the
existing index reconciliation path.

## Desktop behavior and verification

Every task row is an HTML5 drag source and drop target. The transfer payload contains only a
version and task ID, which also permits dragging between Bigbox windows. The target indicates
before/after position from the pointer midpoint and submits one relative reorder request. On
success the normal history API redraws the sidebar, and the existing cross-window invalidation
channel refreshes other windows.

Tests cover metadata migration, pin/archive lane reset, same-lane reorder, cross-lane rejection,
journal replay, index rebuild, pagination, API validation, frontend payload/visual hooks, static
checks, and the complete repository regression suite.

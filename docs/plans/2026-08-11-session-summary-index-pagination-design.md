# Session summary index and pagination design

## Problem

The task sidebar polls `/api/history` every five seconds. The endpoint currently opens and
parses every authoritative Session JSON, including complete message history, sorts all
tasks in memory, and only then returns at most 100. Cost therefore grows with total message
volume rather than the number of visible task rows, while tasks after the first 100 have no
UI access path.

## Considered approaches

1. Add `offset` to the existing endpoint. This exposes older rows but preserves the full
   JSON scan on every page and every poll, so it does not solve the performance defect.
2. Replace Session JSON with SQLite. This improves queries but violates the current
   authoritative, inspectable task-state boundary and turns a derived-view problem into a
   risky storage migration.
3. Keep Session JSON authoritative and maintain a discardable SQLite summary index. This
   is the selected design: hot list reads become compact indexed queries, while corrupt or
   missing derived state can be rebuilt from JSON without losing task data.

## Data contract

The index stores only task-list fields: task identity, source filename/signature, update
time, pin/archive/delete flags, message count, latest user preview, bounded execution state,
and metadata needed to re-evaluate task permissions. Every Session write atomically replaces
the JSON first, then upserts its derived row while holding the existing Session lock.

At startup the index compares filename, size, and nanosecond mtime with each JSON file.
Missing or changed rows are rebuilt; rows whose source file disappeared are removed. If the
database cannot be opened or queried, it is recreated from authoritative JSON. Apart from a
bounded latest-user task preview, no message history, assistant response, attachment content,
secret, or checkpoint state is copied into the index.

An index update happens only after the JSON replacement succeeds. Index failures are logged
and never fail the authoritative Session save. Reads attempt repair and otherwise fall back
to a correct full JSON scan, so loss of the performance layer degrades speed rather than task
availability.

## API and UI

`GET /api/history` gains bounded `offset` and `archived_only` parameters and returns
`items`, `count`, `total`, `limit`, `offset`, and `has_more`. Existing `include_archived`
behavior remains compatible. The sidebar initially fetches a bounded page, offers an
explicit load-more action, and refresh polling reloads only the already visible window.
Search is evaluated against the complete compact index before pagination, not only the
currently loaded browser page. Search text is bounded and derived from task ID, title,
latest-user preview, agent/type, and project name/path; schema migration backfills existing
rows without changing Session JSON.

## Verification

- Existing JSON files populate a fresh index.
- Changed JSON and deleted files reconcile on restart.
- Save, metadata update, fork, and tombstone update their derived rows.
- The index never contains message bodies or assistant output.
- More than 100 tasks can be paged without duplicates or omissions.
- An old task beyond the first 100 can be found directly through indexed search.
- History reads do not call `SessionStore.load` or parse Session JSON after reconciliation.
- Corrupt index recovery preserves all authoritative tasks.
- Focused API/UI tests, static checks, and the complete suite pass.

An informational local benchmark with 300 tasks and 40 long assistant messages per task
measured approximately 3685 ms for the old full JSON scan and 5.1 ms for the summary query.
Timing is not a test gate; tests enforce the structural no-full-load invariant instead.

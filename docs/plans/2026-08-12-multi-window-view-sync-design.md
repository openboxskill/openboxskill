# Multi-window task view synchronization

## Problem

Each desktop window owns its selected task through `sessionStorage`, which is correct, but
task mutations were only discovered by a five-second history poll. A completed run, Goal
change, rename, archive, or mobile-triggered update could therefore leave another visible
window stale. Running the same poll rate in hidden windows also multiplied server and SQLite
work without improving the foreground experience.

## Decision

Keep selected-task state local to each window. Share only value-free invalidation events:
schema version, random sender ID, event kind, optional task ID, and timestamp. Deliver them
through `BroadcastChannel`, with the browser `storage` event as a compatibility fallback.
No message content, project path, permission value, model output, or credential crosses this
channel.

A receiving window coalesces bursts, refreshes its indexed task list, and reloads task content
only when the invalidated task is already selected and the window has no local active run.
Mutating API responses publish invalidations, and run settlement publishes a final event so
other windows observe persisted output rather than only the initial request.

The server remains authoritative. Polling is retained for changes produced outside the local
browser, including mobile and automations. Foreground task history polls every five seconds and
the selected mobile inbox every two seconds; both drop to thirty seconds in hidden windows and
refresh immediately when made visible.

## Safety and failure behavior

- Independent windows never force each other to switch tasks.
- Unknown schema versions, malformed storage values, and self-originated events are ignored.
- Channel failure does not block any API request or task mutation.
- The existing server poll repairs missed or reordered browser events.
- An active local run is never replaced by a cross-window task reload.

## Verification

Frontend contract tests require both transports, final run invalidation, active-task guarding,
and visibility-aware polling. JavaScript syntax and the full Python suite remain regression
gates.

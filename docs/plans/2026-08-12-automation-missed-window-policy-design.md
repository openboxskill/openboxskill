# Automation missed-window policy

## Problem

Bigbox currently claims the oldest due occurrence after startup and advances one
occurrence at a time. After a long sleep this can silently create an unbounded
catch-up loop. The run history also cannot distinguish an on-time run from work
that was delayed by an offline machine.

Official OpenAI documentation describes durable automation use cases but does
not publish a missed-window algorithm. Bigbox therefore exposes the behavior as
an explicit local policy instead of claiming an undocumented Codex default.

## Policies

Every automation stores a grace period. A run is considered missed when more
than one occurrence is due or the oldest occurrence is older than that grace.

- `coalesce` (default): execute once for the newest due occurrence and advance
  to the first future occurrence. The run records the full missed range and how
  many earlier occurrences were collapsed.
- `skip`: create a terminal, non-executing `skipped` history receipt for the
  missed range, then advance to the first future occurrence. It does not consume
  retry budget or create a failure notification.
- `catch_up`: execute the oldest due occurrences sequentially, capped by
  `max_catch_up_runs` (1-20). Any excess occurrences are recorded as skipped in
  the first receipt. Durable batch state survives task deferral, retries, and a
  process restart; after the cap it advances directly to the future occurrence.

Normal scheduler polling inside the grace period keeps the existing single-run
behavior.

## Persistence and recovery

Automation definitions gain policy, grace, and catch-up limit fields. Durable
catch-up batch identity, remaining count, and future boundary live on the
automation row. Run rows gain policy, missed count/range, and batch identity.
Retries retain the same execution identity and do not consume another catch-up
slot. Busy-task deferral changes only the retry time, preserving the deferred
schedule and batch state.

All schema changes are additive migrations with conservative defaults matching
the new `coalesce` policy. Invalid persisted policy state fails closed rather
than guessing.

## Interface and verification

Create/edit forms expose plain-language policy choices, grace minutes, and the
catch-up cap. Run history labels skipped and recovered runs. Tests cover all
three policies, grace behavior, retry/defer preservation, restart persistence,
schema validation, API round trips, and rendering. Full regression and a real
browser layout check remain required.

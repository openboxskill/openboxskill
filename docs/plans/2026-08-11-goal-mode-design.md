# Bigbox Goal mode design

## Product contract

A Goal belongs to one task thread and carries an outcome, measurable success
criteria, constraints, status, and run history across restarts. The original
goal text is also the first task prompt when created with `/goal`. Follow-up
messages steer the same goal. Goal mode never expands filesystem, command,
network, or approval authority.

The user controls `pause`, `resume`, `edit`, and `clear`. A successful run does
not by itself complete the whole goal. Completion requires explicit evidence.
An apparent blocker is observed without ending the goal; only the same blocker
on three consecutive goal turns changes it to `blocked`. Resuming a blocked
goal starts a fresh blocker epoch.

## Alternatives considered

### Store Goal only in browser state

Rejected because refresh, desktop restart, mobile access, and runtime rebuild
would lose the goal. It would also make status claims unauditable.

### Embed Goal only in Session JSON

This would preserve fork snapshots but every ordinary session save would need
to coordinate goal revisions and append-only transition history. It also mixes
conversation facts with a state machine that has independent concurrency and
recovery requirements.

### Dedicated SQLite state machine bound to thread identity

Selected. It gives atomic transitions, one-unfinished-goal enforcement,
restart recovery, and append-only events while Session JSON/JSONL remains the
conversation authority. Fork and deletion explicitly coordinate both stores.

## Data and transitions

`goals.sqlite` contains current/historical Goal rows and `goal_events`. A
partial unique index permits only one `active`, `paused`, or `blocked` Goal per
thread. Supported transitions are:

- create -> active
- active -> paused, complete, cleared, or blocked after threshold
- paused -> active or cleared
- blocked -> active or cleared
- complete/cleared -> terminal; a new Goal may then be created

Editing increments a revision. Run records retain only bounded, redacted
evidence. Permanent session deletion erases Goal objective, criteria,
constraints, evidence, and event payloads while retaining content-free audit
shape.

## Runtime and interface

The graph reloads the current Goal immediately before every specialist call,
so runtime rebuilds and concurrent UI controls cannot leave stale prompt state.
The bounded context renders the Goal above lower-priority history and project
rules. At run completion, the Goal records run ID, status, and evidence without
automatically claiming the overall objective is complete.

The desktop interface exposes a progress row above the composer. `/goal <text>`
persists the Goal before submitting the same text as the first prompt. History,
restored sessions, and forks carry independent Goal state.

## Verification

- state transition and restart tests;
- completion-evidence and three-blocker enforcement tests;
- context and graph integration tests;
- API create/pause/edit/resume/clear/event tests;
- fork and deletion-boundary tests;
- frontend command/progress-control structure tests;
- full repository regression suite.

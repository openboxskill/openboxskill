# Project profiles and effective rule visibility

## Decision

Bigbox stores per-project defaults in its own local SQLite data, keyed by the
authorized canonical project path. It does not create a hidden Bigbox file in a
user repository. This avoids dirtying Git worktrees and keeps removal reversible.

`AGENTS.md` and `AGENTS.override.md` remain the only project-rule bodies. The
profile API resolves the same global-to-root-to-current-directory chain used by
the Agent runtime and returns bounded content, provenance, precedence, truncation,
and content hashes. The UI therefore displays runtime truth, not a second copy.

## Mode precedence

An explicit task switch is authoritative (`source=user`). Otherwise, the current
authorized project's configured default is applied (`source=project`); projects
without a configured default use Build (`source=system`). Project changes can
update project-derived modes, but never overwrite a user-selected task mode.
Forks inherit the resolved mode and source.

## Safety and recovery

Profile writes validate the project through ProjectCatalog and append a bounded,
content-free audit event. Rule files are read-only. Chat, AG-UI, and automation
paths resolve the mode server-side immediately before graph invocation. Existing
run/queue/checkpoint locks continue to prevent mid-run mode changes.

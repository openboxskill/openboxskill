# Codex capability parity roadmap

## Phase 1: project instruction chain

- Discover global and nested `AGENTS.md` / `AGENTS.override.md` files.
- Enforce project boundaries and bounded reads.
- Inject ordered rules into specialist context.
- Expose source paths and truncation in execution metadata.
- Verify loader, budgeting, graph integration, and permission invariants.

## Phase 2: durable Goal kernel

- Add a persisted Goal record owned by a task.
- Implement active/complete/blocked transitions and continuation audit.
- Feed goal state into context without duplicating conversation truth.
- Add APIs and non-technical task status controls.

## Phase 3: automations

- Persist schedules, timezone, next run, enabled state, and target task.
- Wake the normal runtime with the same permission policy.
- Record each run and deliver local notification outcomes.
- Support pause, edit, delete, bounded retry, and optional task archive.

## Phase 4: Git worktrees

- Create task-owned worktrees under an explicit managed directory.
- Bind branch and worktree identity to task/run metadata.
- Add safe status, diff, stage, commit, push, and PR handoff actions.
- Prove ownership before cleanup and preserve dirty work.

## Phase 5: traceable subagents and capabilities

- Persist child scope, lifecycle, messages, result, and evidence links.
- Enforce concurrency and inherited authority limits.
- Unify Skills, MCP, plugins, browser, and computer-use health and permissions.
- Add end-to-end recovery and denial tests.

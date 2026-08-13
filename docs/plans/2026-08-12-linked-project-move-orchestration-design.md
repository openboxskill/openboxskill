# Linked project-move orchestration

## Decision

A task project move may own an unfinished Goal, scheduled Automations, and managed Git
worktrees. Silently carrying them across projects is unsafe, but forcing users to discover and
delete every blocker is incomplete task management. The selected design extends the existing
revision-bound move into an explicitly reviewed, retry-safe orchestration.

Two alternatives are rejected. Automatically clearing a Goal loses the user's contract and
evidence. Relabelling a worktree as belonging to the new project lies about its Git repository.
Instead, a Goal crosses the boundary as a paused semantic restart, Automations are temporarily
paused and retargeted, and clean worktrees are removed while their Git branches are preserved.
Dirty, missing, errored, or currently running objects remain hard blockers.

## Durable ordering and retry

The existing message-queue mutation claim remains held across the full operation. The server
validates every requested resolution before changing any store, then executes only safe-forward
steps:

1. mark the Goal paused at a `semantic_restart` boundary and clear run leases, blocker streaks,
   run evidence and audit state while preserving its objective, criteria and constraints;
2. atomically mark each Automation with the move ID and previous enabled status, pause it, and
   replace its project context;
3. remove explicitly approved clean managed worktrees without deleting their branches;
4. atomically move the authoritative Session to the target project in Plan mode;
5. re-enable Automations that were enabled before the move.

Goal and Automation rows persist the opaque move ID and opaque source/target project IDs. An
exact retry repeats no semantic reset and can finish Automation re-enablement after a crash.
Crashing before the Session write leaves the Goal and Automations paused, which is safe. Crashing
after it leaves the Session in Plan and exact retry completes finalization. No journal or receipt
duplicates absolute paths or message content.

## User contract

Selecting a destination first opens a preflight view listing the Goal, Automation names/statuses,
and worktree branch/dirty state. The user must explicitly enable each available resolution:

- “目标按新项目重新开始（保持暂停）”;
- “把自动任务改绑到目标项目”;
- “清理干净的工作树（保留分支）”.

The confirm button stays disabled for unresolved or unsafe blockers. The execution response
reports each migrated object and any Automation that remains paused because finalization failed.
The Session move itself is still successful only after all required pre-Session steps succeed.

## Verification

Store tests cover schema migration, move-ID idempotency, evidence reset, enabled-state restoration,
and running-object rejection. Lifecycle fault-injection tests stop after every stage and retry the
same move ID. API tests cover preview freshness, explicit option enforcement, dirty worktree
blocking, and structured results. Browser tests cover reviewed migration and cross-window refresh;
the full repository suite remains the final regression gate.

# Safe task project move

## Problem and alternatives

The sidebar groups tasks from `state.project_context`. Moving a row between project groups is
therefore not a visual preference: it changes the checkout and working directory used by later
file, command, delegated coding, memory, and project-rule operations. A browser-only group field
would create a dangerous split where the task appears under the new project but still executes
inside the old one. Rewriting only `project_context` is also insufficient because a recoverable
run, Goal continuation, automation, managed worktree, Build mode, or source-scoped task permission
could resume against a different checkout.

Three approaches were considered. A cosmetic grouping field is rejected because display and
execution would disagree. Automatically retargeting every linked runtime object is rejected
because automation schedules, worktree branches, and Goal success evidence need separate user
decisions. The selected approach is an explicitly confirmed, fail-closed Session migration that
proceeds only when those linked objects are absent.

## Migration contract

The client submits a unique move ID, the Session `updated_at` revision it observed, an authorized
target project identity (or an explicit unbind request), and `confirmed=true`. The project catalog
resolves opaque project ID first and rejects unknown, ambiguous, external-unbound, or unauthorized
paths. A retry with the same move ID and target is idempotent; a different move against a changed
Session revision returns a conflict rather than overwriting newer messages or metadata.

Before mutation the lifecycle checks:

- no active or queued message owns the task;
- no running or recoverable checkpoint exists;
- no unfinished Goal is attached;
- no Automation still targets the task;
- no non-removed managed worktree is owned by the task.

These checks are blockers, not implicit cleanup. The UI reports which object must be paused,
completed, deleted, or retargeted. A dedicated message-queue mutation claim excludes new runs,
queued messages, Goal creation, Automation creation, and worktree creation for the complete
asynchronous check-and-write interval. The final Session mutation also holds the Session store
lock.

## Result and security boundary

Messages, title, pin/archive state, fork/handoff provenance, summaries, and immutable audits stay
intact. Current runtime state is reset to a pending task with only the normalized target project
context. Collaboration mode becomes user-selected Plan, task-level permission overlays are reset
to the canonical empty policy, selected files and worktree aliases do not transfer, and sidebar
rank is cleared because the task enters a different project lane. Global and administrator
permissions remain authoritative and are never expanded.

Metadata stores a content-free receipt: move ID, source and target opaque project IDs, and move
time. No source or target absolute path is duplicated into the receipt. The ordinary Session
atomic replace is sufficient because only one authoritative JSON document changes; derived index
failure remains recoverable from that document.

## Desktop and verification

Project group headers accept the existing task drag payload. Task actions also expose “移动”,
opening a dialog backed by the authorized project catalog so empty projects remain selectable.
The dialog shows the target checkout name and explains that the task becomes Plan and temporary
permissions are cleared. A second confirmation is required before the API call. Successful moves
reload history, switch the active task to its normalized target context, and notify other windows.

Tests cover project identity authorization, stale revision, exact retry, all five blockers,
permission/mode/runtime reset, source evidence preservation, target dialog and drag headers, and
cross-window invalidation. Browser verification covers project-to-personal and personal-to-project
moves, Plan restoration, message preservation, immediate second-window refresh, and console errors.

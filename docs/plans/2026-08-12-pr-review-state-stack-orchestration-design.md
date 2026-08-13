# PR review state and stack orchestration design

## Outcome

Expose GitHub's real review-thread, changed-file viewed state, and native pull-request stack in Bigbox. All writes stay bound to the exact reviewed head OID and explicit fork remote. Stack refresh runs bottom-to-top, stops dependent entries after a failure, and reports partial results instead of claiming atomic success.

## Source of truth

- `PullRequest.reviewThreads` supplies thread IDs, resolution state, location, permissions, resolver, and comments.
- `PullRequest.files.viewerViewedState` supplies the viewer-specific file state.
- `PullRequest.stack` and `stackEntry` supply native stack identity, base, size, position, and ordered entries.
- GitHub GraphQL mutations `resolveReviewThread`, `unresolveReviewThread`, `markFileAsViewed`, and `unmarkFileAsViewed` perform the corresponding writes.
- GitHub exposes stack membership as read-only data. Bigbox therefore composes its already head-locked `updatePullRequestBranch` operation rather than inventing a stack mutation.

## Safety and consistency

1. Read all paginated threads, thread comments, files, and stack entries with bounded limits.
2. Before a write, re-read the selected PR, re-bind a fork head remote, verify the exact 40-character head OID, and verify that the thread or file belongs to that PR.
3. Treat already-achieved thread/file states as idempotent success without issuing a mutation.
4. After mutation, re-read the same resource and require the requested state.
5. Audit thread node IDs and hashes of file paths, not comment bodies or raw file paths.
6. A stack plan only accepts one managed worktree per native stack entry. Repository, PR number, head OID, base/head relationship, and position must all agree with GitHub.
7. Stack refresh executes position 1 upward. A failed entry causes all higher positions to return `blocked` with the failed predecessor; completed lower entries remain explicit.

## API and tools

- Extend managed PR status with `review_threads`, `files`, and `stack`.
- Add confirmed endpoints/tools for thread resolution and file viewed state.
- Add a read-only stack plan endpoint/tool and a confirmed stack refresh endpoint/tool.
- External writes always require approval; stack plan remains read-only and is allowed in plan mode.

## UI

Render review threads separately from general discussion, with permission-aware resolve/reopen controls. Render changed files with viewed toggles. Render the native stack in order and require a preview before enabling bottom-to-top refresh.

## Verification

Unit tests cover pagination, projection, ownership checks, idempotency, mutation receipts, changed-head rejection, stack mapping, ordering, stop-on-failure, API confirmation, tool risk, DOM wiring, lint, full tests, and a browser smoke test.

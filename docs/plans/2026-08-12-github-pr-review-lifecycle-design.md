# GitHub PR review lifecycle design

## Decision

Extend the existing managed-worktree GitHub CLI boundary. This keeps repository
resolution, credential ownership, process isolation, approvals, and value-free
audit in one place. A direct REST client would duplicate authentication and a
plugin-only implementation would make core delivery behavior optional.

## Read model

`pull_request_status` resolves the exact managed branch and GitHub remote, then
uses `gh pr view <branch> --json ...`, followed by the pull-request review-comment
API for inline threads. The public projection contains PR
identity, base/head names and OID, draft/state/merge state/review decision,
bounded review and conversation text, and normalized check results. It never
persists comment bodies, review bodies, titles, URLs containing query strings, or
CLI output. Read failures do not create mutation audit rows.

## Mutations

`update_pull_request` can change title, body, base, and draft state. The body is
sent through stdin, while the audit stores only field names and character counts.
`merge_pull_request` requires explicit confirmation at the API/tool boundary,
one of merge/squash/rebase, and the exact reviewed head OID. Immediately before
merging it reloads authoritative PR state and rejects draft/closed PRs, changed
heads, requested changes, non-clean merge state, and incomplete or failed
checks. It invokes `gh pr merge --match-head-commit`, never `--admin`, force push,
or an implicit branch selection. Retrying after GitHub reports the PR merged
returns the current merged state rather than attempting another mutation.

Every remote mutation is recorded through `worktree_actions`. Audit arguments
contain repository, PR number, method, booleans, field names, and text lengths;
results contain bounded IDs/state, not review content or PR body.

## Surfaces and verification

The worktree API exposes status, update, and merge routes. Registered agent tools
use read risk for status and always-approved external-side-effect risk for update
and merge. The delivery panel renders checks and review conversations, allows
editing PR metadata, and requires a second confirmation for a head-bound merge.

Tests mock `gh` and prove exact branch/repository selection, normalized checks,
bounded comment projection, stdin body handling, value-free audit, head drift and
failed-check rejection, `--match-head-commit`, idempotent merged reads, API
validation, tool registration, and frontend wiring.

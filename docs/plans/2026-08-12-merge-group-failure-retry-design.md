# Merge group failure evidence and safe retry

## Goal

Expose the GitHub merge group that currently contains a managed pull request,
show its GitHub Actions failures, and allow an explicitly confirmed retry of
failed jobs without ever targeting a stale pull-request head or an older merge
group.

## Identity boundary

GitHub's `MergeQueueEntry.headCommit` is the pull-request head. The synthetic
merge-group commit is instead exposed as `head_sha` on workflow runs triggered
by the `merge_group` event. Bigbox therefore accepts a run as current only when:

1. the managed pull request is still open and bound to the selected head remote;
2. its full head OID matches both the user's preview and the current queue entry;
3. the workflow run belongs to the same repository, has event `merge_group`,
   names the pull request in `pull_requests`, and was created after enqueueing;
4. the user's full merge-group OID, workflow-run ID, and run attempt all match a
   fresh read immediately before mutation.

No branch-name parsing is used as proof of identity.

## Read model

The normal PR status includes a bounded `merge_group` projection while the PR is
queued. Runs are grouped by their exact `head_sha`; the newest group after the
current enqueue time is selected. Each run exposes only delivery evidence:
workflow/run IDs, name, attempt, state, conclusion, timestamps, URL, and bounded
failed-job names/states. Logs and environment data are not persisted.

## Mutation

Only GitHub Actions runs with conclusion `failure` are retryable. Bigbox calls
GitHub's `rerun-failed-jobs` endpoint after all identity checks, then re-reads the
run and records an acceptance receipt. Third-party check suites remain read-only
because re-request ownership and behavior belong to their GitHub App.

Every retry is a separately audited external action. The audit stores repository,
PR number, full PR/group OIDs, run ID, and expected attempt, but no logs or token.

# Automation completion archive policy

## Outcome

An Automation may request that its owning task be archived after the final successful
scheduled execution. The policy applies only when the schedule becomes completed. It does
not archive recurring tasks after an ordinary success, and explicit manual runs never archive.

## Durable boundary

The Automation database is authoritative for execution and compensation. A successful run
writes an `archive_status=pending` receipt in the same transaction that marks the run
succeeded. The scheduler claims that receipt, reserves the task against runs, queued messages,
and metadata changes, archives the authoritative Session, runs the idempotent SessionEnd Hook,
then marks the receipt succeeded. A process restart converts an abandoned processing receipt
back to pending before polling resumes.

## Safety invariants

- Failure, retry, deferral, cancellation, missed-run skip, and manual execution do not archive.
- Catch-up batches archive only after their final scheduled success completes the schedule.
- The manual-run endpoint claims only the requested Automation.
- Session metadata and its summary index remain the source of truth for the archived lane.
- Archive receipt internals are not added to mobile task views.

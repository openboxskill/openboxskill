# User profile field management design

## Decision

Keep `user_profile.json` as the local authoritative profile, but replace the current
unlocked read/merge/direct-write behavior with a versioned atomic envelope and field-level
operations. This preserves the local-first boundary while preventing concurrent updates
from silently losing each other.

Alternatives considered:

1. Keep writing a plain mapping and add API endpoints. This leaves lost updates and cannot
   prove which version a user edited.
2. Move the profile into SQLite. Transactions are easy, but it introduces a second source
   of truth and silently abandons the established portable JSON profile.
3. Recommended: JSON envelope `{schema_version, revision, values}` written by same-directory
   temporary file plus `fsync` and atomic replace; append lifecycle events to
   `profile_events.jsonl`.

## Mutation and audit contract

Every update/delete accepts an optional `expected_revision`. A mismatch returns a conflict
without writing. Successful mutations increment revision exactly once. The audit log uses
two events: `prepared` before publication and `committed` after atomic replacement. On
startup/read, an envelope revision newer than the last committed event produces a sanitized
`recovered_commit` event, so a crash after publication cannot leave the audit permanently
ambiguous.

Audit events contain field names, operation, actor, revision, and timestamps, but never old
or new field values. Secret-like field names (`api_key`, token, password, cookie, private
key, credentials) are rejected instead of storing a useless redaction marker in the user
profile. Values still pass recursive secret redaction for credentials embedded in ordinary
notes.

Legacy plain-mapping profiles load as revision zero and migrate only on the first mutation.
Reserved envelope keys are never returned to the context engine.

## API and UI

- `GET /api/user-profile` returns values, revision, field types, and bounded audit events.
- `PUT /api/user-profile/fields/{field}` updates one top-level field with an expected
  revision.
- `DELETE /api/user-profile/fields/{field}` deletes one field with explicit confirmation
  and an expected revision.
- The memory pane shows editable field cards, current revision, add-field controls, conflict
  refresh behavior, and a value-free change history.

Top-level fields are intentional: arbitrary dotted paths make deletion and schema behavior
ambiguous. Structured JSON values remain allowed as one field and are edited as JSON.

## Verification

Tests cover legacy migration, atomic replacement failure, optimistic conflicts, parallel
updates, delete/no-op behavior, secret rejection/redaction, recovery audit, restart, API
conflicts, context visibility, and the rendered UI flow.

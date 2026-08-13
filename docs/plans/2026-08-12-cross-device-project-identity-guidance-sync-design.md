# Cross-device project identity and guidance sync design

## Current defect

The encrypted phone connector currently receives Windows absolute paths from the project
catalog and sends those paths back for tree and chat requests. Paths are neither stable when
a checkout moves nor meaningful on another host. The connector also has no route for the
effective AGENTS profile, exact rule file, history, reviewed diff, or permission-bound apply.

## Identity model

Each authorized checkout receives a random persistent `project_id` in Bigbox local SQLite;
the repository is not mutated. A `portable_key` may additionally be derived as a one-way hash
of a normalized Git origin URL. The local ID identifies one exact checkout. The portable key
only groups possible checkouts of the same source and is never sufficient to silently choose
between multiple local candidates.

If a known checkout path disappears and exactly one newly discovered checkout has the same
portable key, the local identity can follow that move. If the old path still exists or several
candidates match, Bigbox keeps distinct local IDs and requires explicit mapping. Raw remote
URLs and embedded credentials are never stored or returned.

Every Bigbox installation also owns a persistent random `project_host_id`. A project reference
from another host is the tuple `(project_host_id, project_id, portable_key)`. It cannot resolve
until the user requests portable-key candidates and explicitly confirms one local project ID.
Mappings can be listed and explicitly deleted; set/delete receipts contain IDs and hashes only.

All project APIs keep absolute-path input for backward compatibility, but normalized context
persists the stable ID. New mobile requests use the ID first and may carry the portable key as
recovery evidence. Resolution still verifies that the resulting path exists beneath current
authorized roots.

## Guidance data flow

The connector gains message types for profile, exact file, version metadata/detail, preview,
and apply. It calls the existing desktop guidance APIs rather than duplicating write logic.
Responses to the phone omit local absolute paths. Apply still requires a task ID, Build mode,
idle/recoverable checks, task/global file permissions, current SHA, one-time preview token,
and explicit confirmation. Encryption authenticates transport but does not grant filesystem
authority.

## Verification

Tests prove stable IDs across store restart and safe path moves, no raw Git remote persistence,
ID-based tree/context resolution, path compatibility, ambiguous portable matches failing
closed, confirmed foreign-host binding and deletion, sanitized connector responses, and mobile
preview/apply using the same local endpoints.

## Mobile task management

The connector also projects the authoritative Session APIs instead of maintaining a second
phone-only task store. It supports paged search, public task detail, continuation, metadata
updates, mode changes, forks, and deletion. Detail is capped at 200 user/assistant messages.
Task list and detail use explicit allowlists: task permission roots, execution traces, tool
results, checkpoints, and all local project paths are excluded. Existing Session idle,
recoverable, archive, fork, and delete checks remain authoritative.

Cross-host task handoff exports a bounded, canonical content bundle rather than Session JSON.
The bundle contains public user/assistant messages, title, source mode, source revision, and an
external project reference. Checkpoints, approvals, goals, summaries, tool output, task
permissions, and absolute paths are excluded. The destination requires the existing explicit
project binding, verifies the bundle hash, derives a deterministic destination task ID, and
atomically creates a new Plan-mode Session with empty task permissions. Retrying the same
transfer returns the same task; unrelated content at that identity fails closed.
The complete suite remains the final regression gate.

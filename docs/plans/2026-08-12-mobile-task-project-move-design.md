# Encrypted mobile task project move design

## Outcome

The encrypted phone connector can preview and execute the same revision-bound,
move-ID-based task project migration used by the desktop UI. It does not copy the
migration rules or gain a filesystem path interface.

## Protocol

- `task_project_move_preview` carries a task ID, observed `updated_at`, and either
  an opaque target `{project_id, project_host_id, portable_key}` or `unbind: true`.
- `task_project_move_execute` carries the same target plus a unique `move_id`, the
  three reviewed linked-object choices, and `confirmed: true`.
- Both messages call the existing `/api/sessions/{thread_id}/project-move` API.
  The desktop API remains authoritative for run/queue exclusion, Goal semantic
  restart, Automation retargeting, worktree safety, Session revision checks, and
  crash-safe retries.

## Cross-host identity

The phone may forward a foreign host/project identity and its credential-free
portable key. `ProjectCatalog` resolves it only through the existing explicit
binding store. A missing or changed binding is returned as a structured,
content-minimized request error; the connector never guesses a checkout and never
accepts a local path in either mobile move message.

## Public response boundary

Preview responses use a strict projection containing only the task revision,
target project ID, Goal summary, Automation summary, worktree branch/safety state,
required review choices, and the unsafe-blocker flag. Execute responses contain a
sanitized task plus linked-object result counts. They exclude local paths, task
permissions, execution traces, Goal evidence/leases/run IDs, Automation prompts or
pending execution IDs, and worktree paths/repository roots.

Local API failures are decoded into `{type: request_error, status, code, message}`
before encryption. Only allowlisted error fields cross the connector; arbitrary
FastAPI detail payloads and local exception text do not.

## Verification

Tests cover both message shapes, strict response projection, foreign target
forwarding, missing-binding errors through the encrypted relay round trip,
explicit binding reuse, execute confirmation, and move-ID retry behavior inherited
from the existing desktop endpoint tests.

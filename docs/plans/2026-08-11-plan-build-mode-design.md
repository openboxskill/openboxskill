# Durable Plan / Build collaboration modes

Each task persists `collaboration_mode`: `build` by default or `plan` after an
explicit user switch. It survives restart, is inherited by forks, and cannot
change while the task is active or queued.

Build mode keeps user-intent-derived execution contracts. Plan mode adds a
server-enforced read-only invariant: only registered read-risk tools can be
granted, even if a message asks to edit, execute, delete, push, or publish. UI
copy and model prompts explain the mode; ToolGrant enforcement is authoritative.

The switch is persisted before a run. Chat and AG-UI routes read it from the
SessionStore and carry it through graph state into contract creation. Results and
task state expose the effective mode for inspection.

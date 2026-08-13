# Task Permission Overlays and Decision Explanations

## Authority and merge semantics

Task permissions are a persistent, user-controlled narrowing overlay on the user-level capability
policy. A task may select a subset of globally authorized roots, add denied or read-only relative
path patterns, and add another command allow/deny prefix layer. It cannot authorize a root outside
the global boundary, override a global deny/read-only rule, widen command mode, or restore a tool
removed by the global policy. Deny wins at every layer.

An empty task overlay inherits the global policy. A non-empty overlay remains attached to the task
until the user clears it. Forking copies the current overlay into the new task as an independent
snapshot. The overlay is stored in session metadata and therefore survives application restarts.
Automations use the overlay of their target task. Active, queued, or recoverable runs cannot change
their overlay; a resumed checkpoint must use the exact policy revision captured at start.

## Runtime enforcement

The normalized overlay is placed in graph state and checkpoint state. Each specialist constructs a
task guard from the fixed runtime workspace, global roots, and task overlay. The guard filters the
execution contract before tools are bound. A selected-root or path restriction removes MCP,
managed Git, and local/cloud coding delegates because their internal effects cannot be constrained
per path. Generic commands require an explicit task command allowlist in that case.

Direct file operations are checked against both the lexical input path and resolved target. Project
commands are checked against the selected working-directory roots and exact argv prefixes. Global
tool-level rules still run afterward, so the effective decision is the intersection of global
policy, task policy, intent ToolGrant, Plan/Build mode, and runtime approval.

## Decision evidence and UI

Permission denial produces a structured decision containing scope, category, stable reason code,
operation, and a SHA-256 rule fingerprint. Durable traces and live events never need the raw rule
value. The task UI translates reason codes into plain Chinese, shows the active task overlay and
its revision, and provides save and clear actions. Global permissions stay in the existing user
panel; task rules are visibly labeled as temporary and narrowing-only.

## Failure behavior and verification

Malformed or externally tampered task policy fails closed. Missing legacy fields migrate to an
empty overlay. Tests cover normalization, non-expansion of roots, global/task deny precedence,
symlink aliases, command intersection, tool withdrawal, task persistence, fork inheritance,
clear, restart, queued/recoverable mutation locks, automation propagation, structured decision
events, frontend rendering, and full regression.

# Trusted Plugin Lifecycle Hooks

## Contract

Bigbox loads lifecycle definitions from enabled Codex-compatible plugins, but plugin trust does not grant command-hook trust. Every command handler has a stable identity and a canonical definition hash. A user must trust that exact hash before it can run; any change to the plugin, matcher, command, timeout, execution mode, or context limit returns the hook to review.

## Discovery

- Use a manifest `hooks` entry when present; otherwise discover `hooks/hooks.json`.
- Accept one or many `./`-relative JSON paths and one or many inline hook objects.
- Resolve paths inside the plugin root and reject links, oversized files, invalid regular expressions, unsupported handlers, unbounded fields, and unknown lifecycle events.
- List hooks even when they cannot run, with explicit plugin, trust, enablement, and definition status.

## Execution

- Matching handlers for one event start concurrently.
- Commands receive bounded JSON on stdin and run with the session working directory.
- The environment is reduced to operating-system necessities plus `PLUGIN_ROOT`, `PLUGIN_DATA`, `CLAUDE_PLUGIN_ROOT`, and `CLAUDE_PLUGIN_DATA`.
- Plugin data is isolated by plugin ID. Hook processes use a new process group; timeout or cancellation terminates the whole group.
- stdout and stderr are bounded. Structured output is parsed according to the event; malformed or unsupported control output fails the hook but does not silently obtain authority.
- Asynchronous handlers have a per-session concurrency limit and cannot block, approve, deny, or rewrite their triggering operation. SessionEnd is always synchronous.

## Runtime boundaries

- `SessionStart` and `UserPromptSubmit` may provide bounded additional developer context or stop the run.
- `PreToolUse` may deny or rewrite input. Rewritten input is passed back through risk, grant, task/global permission, interaction evidence, approval, and action-ledger checks.
- `PermissionRequest` runs only when Bigbox would request approval. It may allow, deny, or defer to the normal broker; it cannot bypass a prior grant or policy denial.
- `PostToolUse` may replace model-visible feedback or stop normal result processing, but it cannot undo side effects.
- `Stop` runs after a turn. `SessionEnd` runs when a main task is archived or deleted.

## Audit and privacy

SQLite stores only hook identity, definition hash, event, outcome, duration, exit code, timeout flag, and SHA-256 hashes of input/output. It never stores prompt text, tool arguments, tool results, hook stdout/stderr, environment values, or secrets. Public APIs expose review metadata and value-free recent events.

## Verification

Tests must prove separate trust, hash invalidation, path containment, timeout tree termination, output bounds, concurrent launch, matcher behavior, PreToolUse deny/rewrite, PermissionRequest allow/deny/defer, PostToolUse feedback, async non-authority, environment isolation, audit redaction, runtime wiring, and browser review controls.

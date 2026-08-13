# Codex Hook Config Layers

## Objective

Load lifecycle hooks from the active Codex configuration layers as well as enabled plugins:

- managed system policy configured by deployment;
- `~/.codex/hooks.json` and inline `~/.codex/config.toml` hooks;
- `<project>/.codex/hooks.json` and inline `<project>/.codex/config.toml` hooks;
- enabled plugin hook declarations.

All matching definitions accumulate. JSON and TOML in the same layer are merged and surface a warning rather than replacing one another.

## Trust boundaries

- User and plugin command hooks require trust bound to the exact canonical definition hash.
- Project hooks require both a hash-bound project-layer trust decision and the individual definition trust decision.
- A change to either project config file invalidates project-layer trust. A change to a handler invalidates handler trust.
- Managed hooks are policy-trusted, always enabled, and cannot be disabled or untrusted through the user API.
- A malformed managed source fails closed for managed Hook execution and is shown as invalid policy state. It does not suppress user or project hooks.
- Project config is resolved from the actual session project root, never from the process startup directory.

## Identity and execution

Definitions have stable IDs derived from source-layer identity, source file, event, matcher group, and handler index. Canonical hashes include source identity and all behavior-affecting fields. Commands still run in the session cwd with bounded input/output, reduced environment, process-tree termination, and value-free audit.

The common discovery API accepts a project cwd. Runtime events use that cwd; the capability browser uses the configured workspace. Plugin scans are cached within one turn, while source files and plugin fingerprints are revalidated before execution.

## Verification

- JSON and inline TOML merge at user and project layers.
- Multiple layers all execute; no precedence replacement occurs.
- Untrusted project layers are visible but inactive.
- Project-layer and handler hash changes independently invalidate trust.
- Managed hooks execute without user trust and reject user mutation.
- Invalid managed config is visible and never executes.
- Existing plugin Hook, lifecycle, performance, API, UI, and full-suite tests remain green.

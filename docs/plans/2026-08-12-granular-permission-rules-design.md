# Granular Permission Rules Design

## Authority and storage

Granular rules are user authority, not repository instructions. They live beside the existing
user-level capability policy in `capabilities.json`; a checked-out project cannot edit a file in
its own tree to grant itself more access. Existing authorized roots remain the outer boundary and
hard-coded secret/runtime paths remain non-overridable.

The policy adds four bounded lists:

- `denied_paths`: root-relative glob patterns denied for every direct file operation.
- `read_only_paths`: patterns readable but denied for write, delete, and execute operations.
- `allowed_commands`: exact argv prefixes; when present, only matching commands may run.
- `denied_commands`: exact argv prefixes that always win over an allow match.

Patterns cannot be absolute or contain parent traversal. Command prefixes are arrays of tokens,
not shell strings, so prefix matching cannot be bypassed with quoting or concatenation.

## Enforcement

A shared `PermissionRules` object is constructed from the normalized capability snapshot and is
passed to direct file and project-command tools. Deny wins. File listing omits blocked entries;
exact reads, writes, and deletes fail with a rule-specific error. Command mode continues to apply
first, so an allow rule cannot expand controlled mode into arbitrary execution.

Subpath restrictions cannot be honestly enforced inside an arbitrary child process or delegated
coding CLI. Therefore, when path restrictions exist, generic command execution requires a
non-empty command allowlist and Codex/Factory/Kimi delegation tools are not registered. This is an
explicit safe degradation rather than a prompt-only promise. Cursor Cloud, MCP and managed Git
tools are also withdrawn because their effects or output cannot be filtered reliably at this
boundary. The file layer checks both the lexical input path and its resolved target so a symlink or
junction cannot rename a denied path into an allowed one. A malformed stored rule policy fails
closed until the user saves a valid replacement.

## Audit and UI

Permission updates append value-free events containing timestamp, before/after policy hashes, and
rule counts. The UI uses line-oriented path patterns and tokenized command-prefix rows (`|`
separates argv tokens), validates them through the API, explains deny precedence, and shows recent
audit metadata. Saving uses the existing runtime generation transition.

## Verification

Tests cover normalization, traversal rejection, deny precedence, read-only behavior, listing
filtering, command allow/deny prefixes, path-restriction command shutdown, delegation removal,
legacy migration, audit privacy, API persistence, runtime reload, and real browser rendering.

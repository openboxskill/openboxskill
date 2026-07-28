# ADR-0002: Trusted execution contracts and durable action receipts

## Status

Accepted for Bigbox v0.8.

## Context

Bigbox v0.7 keeps authoritative conversations in Session JSON and JSONL, while
LangGraph checkpoints preserve graph progress. Tools are registered in a broad
catalog and a planner currently lists possible evidence tools. Neither is a
per-run authorization. Tool success is inferred from Python return behavior,
and a graph checkpoint cannot prove whether an external side effect happened
before a crash.

The trusted execution kernel must narrow authority without replacing LangGraph,
the modular monolith, Session JSON/JSONL, or the degradable MemPalace sidecar.

## Decision

### Tool Catalog is not a ToolGrant

The Tool Catalog describes every installed capability. A typed
`ExecutionContract` derives one expiring `ToolGrant` for one run from the
user-authored goal and structured intent:

- `read`, `write`, `execute`, `destructive`, or `external`;
- allowed tool names and argument constraints;
- invariants such as `read_only`;
- expected artifacts, postconditions, verification commands, and iteration
  budget.

Planner `evidence_tools` remain planning metadata. They do not grant authority.
Tools are filtered before `bind_tools`, then the same grant is validated again
immediately before execution. Unknown tools, risks, constraints, grants, and
expired or mismatched run IDs fail closed.

### Structured ToolResult

Every execution is normalized to a `ToolResult` with `success`, `exit_code`,
bounded `output` or opaque `output_ref`, `changed_paths`, `error`,
`side_effect_id`, and metadata. Legacy string/list/dict tools remain readable
through an adapter, but an explicit non-zero exit code can never be converted
to success. File and command tools return the structure directly.

### Durable Action Receipt

`memory/data/actions.sqlite` is an additive SQLite Action Ledger. It records
run/action/approval facts only. It does not replace:

- Session JSON or JSONL as conversation/audit facts;
- LangGraph checkpoints as graph-state facts;
- the MemPalace Outbox as derived-memory delivery state.

Each side-effect action is identified by a stable action ID and canonical
argument hash. The schema is created with `CREATE TABLE IF NOT EXISTS` and
additive columns, so existing installations need no destructive migration.
Rollback is disabling the ledger and retaining the SQLite file for audit.

Recovery is fixed as follows:

- `succeeded`: reuse the stored result; never replay;
- `failed`: do not retry unless the contract contains an explicit retry policy;
- `started` or `unknown`: reconcile first and never automatically replay;
- `prepared`: execute only while the original grant remains valid;
- denied, timed-out, or cancelled approvals are recorded and move the action
  to terminal `failed`;
- an unconfirmable external state stays `unknown` and is disclosed as such.

Stable idempotency keys are forwarded only when a tool schema explicitly
supports them. File receipts additionally record target paths and before/after
hashes.

### Trust levels

System/developer policy and the typed contract are trusted control data.
User-authored requests are trusted intent but still bounded by policy.
Webpages, recalled memories, curated knowledge, MCP/Skill descriptions, and all
tool output are untrusted evidence. They may inform a result but cannot expand
a ToolGrant or override invariants.

All persisted conversations, tool output, Action Receipt summaries, and
MemPalace transcripts pass through one deterministic redactor before JSONL,
SQLite output fields, or Outbox/transcript writes.

### Claim/evidence boundary

The verified specialist draft is the maximum authority available to
FinalResponse. Deterministic claim validation runs on both the draft and any
model rewrite. Claims about tool calls, file changes, command/test success,
deployment, or completion must map to successful structured `ToolResult` or a
`succeeded` Action Receipt. Unsupported claims are removed or cause fallback to
the grounded draft. `incomplete` and `unknown` states are always disclosed.
An LLM judge may add diagnostics later but can never override hard validation.

## Failure and cancellation semantics

- Approval denial/timeout/cancellation is recorded before returning control to
  LangGraph.
- Subprocess cancellation uses bounded termination. If termination or external
  completion cannot be proven, the receipt becomes `unknown`.
- A crash after side-effect success but before observation/checkpoint recovery
  reuses the `succeeded` receipt.
- A crash while `started` requires tool-specific reconciliation; absent one,
  the action remains `unknown`.
- MemPalace failure never fails the main action, JSONL, Session, or ledger
  write. Its durable Outbox continues retrying with the existing idempotent
  source filename.

## Compatibility and migration

- Existing tool return values are adapted to `ToolResult`; tools are migrated
  incrementally, starting with workspace commands and file side effects.
- Existing Session JSON, JSONL, MemPalace Outbox, and checkpoint SQLite files
  are read unchanged.
- The Action Ledger uses a separate database and additive schema initialization.
- The repository is delivered as a source checkout plus PyInstaller desktop
  artifact. A pip-editable environment is supported for development only;
  no importable wheel runtime is promised until package discovery is redesigned.

## Out of scope

OpenTelemetry, executable Skills, new search adapters, parallel workers, A2A,
MCP v2, converting Python tools to MCP, microservices, PostgreSQL, Temporal,
Qdrant as a fact source, new Agent personas, and a LangGraph/FastAPI rewrite.

## Consequences

Positive:

- Least privilege is enforced at model binding and execution boundaries.
- Side effects survive crashes without blind replay.
- User-visible execution claims are mechanically tied to evidence.
- Existing conversation and memory ownership remains unchanged.

Negative:

- Some legacy tools initially provide less detailed metadata through the
  compatibility adapter.
- Unknown external states require user-visible reconciliation instead of an
  automatic retry.
- The local Action Ledger is single-machine durability, not distributed
  consensus.

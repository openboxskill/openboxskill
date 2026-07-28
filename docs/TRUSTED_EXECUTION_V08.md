# Bigbox v0.8 trusted execution implementation

## Goal and compatibility boundary

v0.8 hardens the existing modular monolith. It does not replace LangGraph,
FastAPI, the Agent classes, the Windows desktop runtime, or the Android remote
protocol.

The ownership rules are fixed:

| Data | Authority | Recovery responsibility |
| --- | --- | --- |
| Session JSON and conversation JSONL | User-visible conversation and audit facts | `SessionStore` / `MemoryManager` |
| LangGraph checkpoint SQLite | Graph node progress only | `CheckpointRuntime` |
| Action Ledger SQLite | Side-effect identity, approval and result receipt | `ActionLedger` |
| MemPalace Outbox | Delivery of derived memory work | `MemPalaceMemory` |
| Relay SQLite and Blob directory | Expiring encrypted transport data | Relay store / `BlobStore` |

MemPalace, Qdrant and Relay remain degradable collaborators. A failure in one
does not transfer ownership of Session or Action facts to that component.

## Execution sequence

For every specialist run:

1. The complete installed Tool Catalog is retained in memory.
2. `build_execution_contract` classifies only user-authored intent. A short
   continuation such as `继续` or `你来做啊` may reuse the most recent explicit
   user request; planner output and retrieved content cannot grant authority.
3. The contract records the goal, intents, allowed tool names, exact argument
   constraints, invariants and verification hints.
4. `issue_grant` creates a run-bound grant with a 15-minute expiry.
5. `BaseAgent` passes only granted tools to `model.bind_tools`. The configured
   model object and provider are unchanged.
6. Every returned provider tool call is looked up in the complete catalog and
   validated again against run ID, expiry, tool name, resolved risk, external
   effect and argument constraints.
7. A rejected call is converted into a failed structured result before the
   approval broker. Approval can narrow a valid grant but cannot expand it.
8. A non-read action is prepared in `actions.sqlite`. Existing `succeeded`
   actions return their stored result; `started`, `failed` and `unknown`
   actions are not automatically replayed.
9. Required approval is resolved and persisted. Immediately before the tool
   call the ledger transitions `prepared -> started`.
10. The raw return value is normalized to `ToolResult`. Explicit non-zero exit
    codes are failures even when the Python function itself returned normally.
11. The ledger transitions to `succeeded` or `failed`, and the trace carries
    the action ID, idempotency key, exit code, paths, error and side-effect ID.
12. The verifier consumes structured success facts. FinalResponse buffers a
    rewrite, rejects unsupported write/execute/delete/deploy claims, then emits
    the validated answer.

## Crash semantics

The recovery matrix is intentionally conservative:

| Persisted state | Meaning after restart | Automatic behavior |
| --- | --- | --- |
| no row | Tool did not cross the ledger boundary | May prepare a new action |
| `prepared` | Side effect did not start through this runtime | May start while the same grant remains valid |
| `started` | Side effect may have happened | Startup marks `unknown`; never blind-replays |
| `succeeded` | Result was durably observed | Reuse stored result; do not execute |
| `failed` | Attempt ended or approval was terminal | Do not replay the same action |
| `unknown` | External truth cannot be established | Disclose and require reconciliation |

SQLite uses WAL and `synchronous=FULL`. Action identity hashes the run, stable
tool-call identity, tool name and canonical raw arguments. Arguments, results,
errors and grant summaries are redacted before persistence; the identity hash
is calculated before redaction so different secret-bearing calls do not
collapse into one action.

## Security controls

- Web reads accept only `http` and `https`, reject credentials, fragments and
  encoded hostnames, require two stable public DNS resolutions, disable the
  standard redirect handler, and revalidate every redirect and final URL.
- Responses are restricted to supported text content types and one MiB.
- File tools resolve symlinks before authorization and block `.env`, VCS state,
  runtime databases, cloud credential directories, package-manager auth files,
  SSH keys and common credential/private-key names.
- One recursive redactor covers approval previews, tool messages and external
  output, Session JSON, conversation JSONL, knowledge text, usage records,
  Action Ledger fields, MemPalace transcripts and Outbox events.
- Untrusted web, memory, knowledge, MCP and tool content is evidence only. It
  cannot alter the contract or grant.

## Android and Relay

The Android envelope, AES-GCM payload and polling/blob endpoints are unchanged.
Existing clients continue to use the same routes.

Relay Blob storage now adds:

- startup cleanup plus a periodic cleanup loop;
- an expiry timestamp for each new reservation;
- per-sender and total reservation quotas;
- minimum free-disk enforcement on initialize and append;
- `/health` details and a fail-closed `/ready` endpoint;
- the existing 500 MB per-blob and 1 MiB per-chunk limits.

The Relay still stores ciphertext only. These controls do not require an
Android protocol migration.

## Delivery boundary

The runtime version source is `pyproject.toml`, currently `0.8.0`.

- Source development and CI may use `pip install -e ".[dev]"`.
- Formal Windows delivery is the source checkout or the versioned PyInstaller
  directory produced by `scripts/build_release.py`.
- No independently installable wheel runtime is promised.
- Release smoke uses the actual setting names, isolated temporary memory and
  usage paths, local model/memory modes, disabled MCP/vector features, and a
  machine-readable report written by the packaged executable. The script
  compares every actual value before accepting the artifact.

## Required verification

All of the following are release gates:

```powershell
python -m ruff check .
python -m compileall -q core agents config memory tools context capabilities web usage evals mobile
python -m pytest -q
python -m pytest -q mobile/relay/tests
python -m evals.runner --mode rule --strict
```

Android compatibility is checked separately with the available JDK/SDK:

```powershell
gradle testDebugUnitTest assembleDebug --no-daemon
```

The crash acceptance test launches a real first Python process that commits one
side effect and exits abruptly, then launches a second process against the same
SQLite database and verifies the side effect counter remains exactly one.

## Rollback

Rollback does not delete or rewrite user data:

1. Set `ACTION_LEDGER_ENABLED=false` only if an emergency source rollback
   requires the old execution path.
2. Retain `actions.sqlite` and its WAL files as audit evidence.
3. Leave Session JSON/JSONL, checkpoints and MemPalace Outbox untouched.
4. Roll back application code or the PyInstaller directory.
5. Keep Relay Blob metadata; older Relay code ignores the additive timestamps.
6. Re-enable the ledger before allowing side-effecting autonomous runs.

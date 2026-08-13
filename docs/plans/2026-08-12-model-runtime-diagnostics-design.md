# Model runtime diagnostics design

## Problem

The current UI treats a configured API key as proof that a provider is usable. It also
collapses the requested provider, the provider selected by `auto`, and the model held by
the current runtime into one label. A client can be constructed while its endpoint,
model ID, credentials, or plan entitlement still fails on the first real request.

## Contract

- Resolve provider selection once through a pure, shared model-resolution object.
- Report configured provider, effective provider, effective chat/decision model, ordered
  candidates, and stable reason codes without exposing keys.
- Treat local configuration checks and live network probes as separate evidence.
- Never perform a paid/network probe during page load or ordinary status requests.
- Run live probes only from an explicit user action, with a short timeout and minimal
  responses. Probe the primary chat path and the structured decision path separately;
  the runtime is verified only when both pass.
- Record sanitized per-target results in a bounded local SQLite history keyed by a
  secret-free configuration fingerprint. The fingerprint covers model IDs, the hashed
  full endpoint, temperature, and reasoning effort so changed runtime semantics cannot
  reuse stale evidence.
- A failed probe is diagnostic evidence; it does not silently rewrite configuration or
  replace a running generation. Runtime configuration remains atomic and rollback-safe.
- Invalidate the visible probe result when provider/model/endpoint configuration changes.

## API and UI

- `GET /api/model-config` and `GET /api/status` return the same structured
  `model_runtime` snapshot.
- `POST /api/model-probe` tests the current effective primary model, then validates real
  structured output from the decision model. Local mode returns successful local-only
  results without making a network request.
- The model pane edits the Qwen decision model and shows requested versus effective
  provider, fallback reasons, chat and decision models, runtime generation, and separate
  probe evidence for both paths.
- The probe button states that it makes two small model calls; it is disabled while the
  probe is running.

## Performance and safety

- Resolution is pure and constant-time.
- Status reads make two indexed SQLite lookups and no network call.
- Probe history is bounded and writes contain no prompt, response, base URL credentials,
  or API key. Error output is reduced to a classified code and exception type.
- Probe calls use the configured decision timeout and a hard upper bound.

## Verification

- Unit-test all explicit and automatic fallback paths and fingerprints.
- Test successful, degraded decision, failed, timed-out, local, cached, legacy-database
  migration, fingerprint invalidation, and secret-redaction behavior.
- Test API contracts and confirm status/config reads never invoke a model.
- Run focused tests, static checks, and the full suite.

# Provider circuit breaker design

Bigbox already falls back from Qwen to OpenAI inside one model call. It does not
share failure knowledge between tasks, so concurrent and subsequent tasks can all
hit the same unavailable provider before falling back.

The runtime will own one SQLite-backed circuit breaker shared by primary,
decision, summary, verification, and final-response model clients. State is keyed
by provider plus a secret-free model/endpoint/credential fingerprint. The
credential contributes only an irreversible SHA-256 digest, so rotating a bad
key starts clean without persisting the key. Network and generic
provider failures open after three consecutive failures, rate limits after two,
and authentication or model/configuration failures immediately. A successful call
clears the consecutive failure count.

An open circuit rejects model calls locally until its cooldown expires. After the
cooldown, an atomic SQLite transaction grants one half-open probe lease. Other
tasks continue to the configured fallback instead of creating a probe storm. A
successful probe closes the circuit; a failed probe opens it again. State and a
bounded transition audit survive process restarts. Provider error messages,
prompts, responses, and credentials are never persisted.

Status APIs expose provider, fingerprint, state, retry time, classified reason,
error type, and failure count. A manual reset endpoint enables an operator to
retry immediately after correcting an external issue. Explicit capability probes
remain separate diagnostic actions and do not silently bypass normal task safety.

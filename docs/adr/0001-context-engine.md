# ADR-0001: Introduce a layered Context Engine

## Status

Accepted

## Context

Bigbox previously passed only a short browser-managed message window to the model. User profile,
long-term memory, knowledge files, task state, and persisted history had no shared selection or
budget policy. Reloading the client could lose the active context.

## Decision

Use an in-process Context Engine with typed layers and a local per-thread JSON store. Context is
assembled in priority order and truncated to a configurable character budget. LangGraph remains
the orchestrator; MemPalace remains the long-term semantic backend.

## Consequences

### Positive

- Context survives page and desktop restarts.
- Prompt size is bounded and observable.
- Storage and retrieval backends remain replaceable.
- AG-UI thread IDs become authoritative session identifiers.

### Negative

- Character counts are an approximation rather than exact model token counts.
- Local JSON sessions are suitable for one personal process, not multi-host concurrency.

## Alternatives Considered

- Browser-only state: rejected because reloads lose context.
- Send all history: rejected because cost and latency grow without bound.
- PostgreSQL/Qdrant immediately: deferred to avoid unnecessary operational complexity in v0.2.

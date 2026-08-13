# Live provider fallback design

## Problem

`auto` currently selects the first provider with a configured key while building the
runtime. If that provider later rejects a request or becomes unreachable, the task fails
even when the second provider is configured. This is configuration selection, not an
operational fallback.

## Contract

- In `auto`, construct an ordered candidate chain: Qwen, then OpenAI, then the existing
  deterministic failure path. Explicit Qwen/OpenAI modes do not silently cross providers.
- Bind the same per-turn Tool Grant to every cloud candidate before invocation.
- If a provider fails before returning a response, record its failed usage event and try
  the next candidate with the identical message history.
- Once a fallback provider succeeds, keep using it for all later tool rounds in that run;
  do not repeatedly retry the failed primary.
- Tag each response with the provider that actually produced it. Agent results and usage
  attribution must use that provider rather than the configured primary.
- Never retry a cancelled run and never broaden tool permissions during fallback.

## Scope

The live chain applies to specialist chat/tool calls, where a provider outage currently
aborts the user task. Structured routing already fails closed to deterministic rules;
summaries and final-response polishing already have deterministic fallbacks and remain
unchanged.

## Verification

- Primary success never calls standby.
- Primary failure calls standby once and records both usage outcomes.
- Tool binding is identical for primary and standby.
- Subsequent tool rounds stay on the successful standby.
- Explicit provider mode never crosses providers.
- Cancellation is propagated without fallback.

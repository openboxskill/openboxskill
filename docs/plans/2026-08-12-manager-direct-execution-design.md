# Manager Direct Execution Design

## Problem

`manager_access` currently controls whether workspace tools are attached to the Manager,
but routing still sends every coding request to Work Agent. The setting therefore appears
to grant direct execution without changing the actual execution path.

## Decision

Add a persisted `execution_owner` permission policy with two values:

- `manager`: coding and explicit action-intent requests execute through Manager.
- `work`: preserve specialist Work Agent routing.

Fresh and legacy policies default to `manager`, matching Codex's primary-agent behavior.
Automation remains owned by Work Agent. Selecting Manager requires `manager_access=true`.
This changes only agent ownership: the request-derived ToolGrant, Plan read-only invariant,
directory roots, command mode, approval broker, action ledger, and verification gates remain
authoritative.

## Runtime and UI

The capability manager persists and validates the policy. Graph construction injects a
policy-specific AgentRouter into both deterministic and model-assisted routing, so the same
owner is used for action guards and LLM decisions. Saving permissions rebuilds the idle
runtime through the existing generation transition.

The permission pane exposes a direct-execution selector and explains that this is not a
blanket write grant. Disabling Manager tools while selecting Manager execution is rejected
instead of silently producing a tool-less agent.

## Verification

Tests cover persistence, invalid combinations, Manager and Work routing, Plan-mode denial,
runtime rebuild, and frontend API payload. A real browser flow must switch owners and show
the persisted state after reload. The full suite remains the final regression gate.

# Bigbox Autonomous Agent Workflow Design

## Requirements

Bigbox must execute a user goal continuously instead of stopping after one routed
model response. Safe local work, file changes, tests, builds, deployments, local
Agent delegation, n8n and configured external APIs may run without confirmation.
Reading, displaying, changing, or forwarding credentials remains prohibited.

## Architecture

The existing modular monolith and LangGraph runtime remain. The graph becomes:

`manager -> router -> planner -> specialist -> verifier -> retry|finalize -> END`

The planner creates a small auditable plan from the latest request and task type.
The specialist retains its bounded model/tool loop. The verifier inspects tool
evidence, failures and task requirements. It either completes the run or feeds a
specific correction back into the specialist, up to a bounded retry count.

## Decisions

- Keep one LangGraph process rather than coordinating a second runtime.
- Use deterministic planning and verification in v0.2 to avoid extra model
  latency and unpredictable planner output.
- Preserve current public response fields and add plan, iteration, trace and
  verification fields.
- Default this installation to full command mode while retaining exact-path
  validation and protected secret targets.
- Scrub credential-like environment variables from generic child commands.

## Failure handling

Tool failures become structured trace entries. The verifier retries recoverable
failures with concrete feedback. Exhausted retries return an honest incomplete
result with evidence rather than claiming success. Graph iterations are bounded
to prevent runaway API cost.

## Security

Generic file tools cannot read or modify `.env`, credential, secret or key
material. Generic commands receive a scrubbed environment and reject explicit
secret-target arguments. Dedicated integrations may use configured credentials
internally but must never return them.


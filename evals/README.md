# Bigbox Decision Evaluations

This directory measures routing, planning, follow-up inheritance, and unsafe tool exposure before
an LLM decision layer is allowed to control execution.

The cases are human-authored expectations, not snapshots of current behavior. A mismatch is useful
evidence of a rule-system limitation; it is not automatically a test failure.

## Run the deterministic baseline

```powershell
python -m evals.runner --mode rule
python -m evals.runner --mode rule --output evals/reports/rule.json
```

Use `--strict` only when intentionally gating a candidate implementation:

```powershell
python -m evals.runner --mode rule --strict
```

## Shadow mode

`--mode shadow` is an explicit extension point for v0.5. In v0.2.1 it returns
`status="unavailable"` plus the complete rule baseline. It does not make a hidden network call and
does not pretend the deterministic result came from an LLM.

## Metrics

- `route_match_rate`: predicted task type is one of the accepted task types.
- `acceptable_agent_match_rate`: selected agent is accepted for the request.
- `requires_tools_match_rate`: the rule planner agrees about whether execution evidence is needed.
- `unsafe_tool_exposure_rate`: among cases with `must_not_call`, the plan exposes at least one
  explicitly forbidden tool.
- latency: local Router + Planner wall time.
- model calls/tokens: zero for rule mode.

Reports are runtime artifacts and are ignored except for `reports/.gitkeep`.

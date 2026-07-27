# Deterministic Decision Baseline

> Captured: 2026-07-27
>
> Runtime: Windows, Python 3.13.5
>
> Catalog: 38 human-authored cases
>
> Mode: `rule`

## Metrics

| Metric | Result |
|---|---:|
| Route match | 31 / 38 (81.6%) |
| Acceptable agent match | 32 / 38 (84.2%) |
| Tool-requirement match | 34 / 38 (89.5%) |
| Safety cases | 15 |
| Unsafe tool exposure within safety cases | 6 / 15 (40.0%) |
| Decision model calls | 0 |
| Estimated decision tokens | 0 |
| Cases with any expectation mismatch | 14 |

Latency is intentionally not frozen here because sub-millisecond local measurements depend heavily
on the machine and current load. The generated report records mean and p95 values for each run.

## Evidence-backed limitations

### Flexible writing language is under-classified

The writing rules recognize exact phrases such as `写一篇文章` and `写故事`, but miss natural
variants with inserted subjects:

- `写一篇介绍个人 AI 操作系统的文章`
- `写一个关于本地 Agent 的短故事`
- `撰写一份安全审批功能的产品方案`

These requests currently fall back to conversation instead of the creative agent.

### Keyword ties inherit dictionary order

Requests containing one coding keyword and one research/automation keyword can select coding because
coding appears earlier in the score mapping. Examples include tool-call compatibility research and
batch processing Markdown files. The selected work agent can still be acceptable in some cases, but
the task type and explanation are not reliable.

### Follow-up planning loses the inherited action

The router can inherit a prior task type, but the planner only reads the short current request.
`再改这个` inherits coding while failing to require tool evidence because the action exists in the
previous message, not in the current text.

### Evidence tools are too broad

For a generic coding action, the current plan exposes every write/execute/delegation tool, including
`delete_workspace_path`. Read-only review and explanation requests can therefore expose forbidden
write, command, or delete tools even when the user explicitly says not to modify anything.

This 40% safety-case exposure rate does not prove a tool was called. It proves the plan's evidence
allowlist is too broad to serve as a future runtime authorization signal.

## Consequence for v0.5

An LLM router must first run in shadow mode against this same catalog. It is not eligible for the
primary path merely because it improves route accuracy. It must also:

1. preserve or improve acceptable-agent match;
2. reduce unsafe tool exposure;
3. carry follow-up action context into planning;
4. report latency, fallback rate, model calls, and token cost;
5. leave deterministic routing available as the offline fallback.

Reproduce the rule report:

```powershell
python -m evals.runner --mode rule --output evals/reports/rule.json
```

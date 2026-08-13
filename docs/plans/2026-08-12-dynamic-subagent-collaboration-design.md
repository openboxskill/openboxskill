# Dynamic subagent collaboration design

Bigbox previously created children only from the initial deterministic request
split. Each child had a parent inbox, but children could not discover or message
siblings, a single specialist could not spawn the first child, and process restart
marked a child interrupted without a child-owned resumable boundary.

The parent run now owns a persistent bounded task tree. Planned and dynamic
children share the same store, but dynamic creation is allowed only while the
parent run is live. It copies the parent's immutable authority snapshot; callers
cannot supply roots, permissions, mode, approval policy, or concurrency. Agent
type must be in `allowed_agents`, and an atomic per-run limit prevents recursive
spawn storms. A stable digest of sender, role, task type, and request makes
repeated tool calls idempotent.

Every child mailbox message records sender and recipient identities. Delivery is
allowed only between children with the same parent run and is consumed FIFO at a
safe execution boundary. Cross-thread or cross-parent delivery fails closed. The
same collaboration tools are available to ordinary specialists, so a single task
can create its first child, and to child specialists, so a child can add a sibling
or share a finding.

Each child persists a bounded checkpoint with phase, completed iteration count,
verification, bounded result, trace, and a directive suffix. Checkpoints use an
optimistic revision guard and never contain credentials, process handles, or
expanded authority. If execution stops after a terminal verification was saved,
the resumed parent finishes that child from its checkpoint without invoking the
agent again. Earlier phases restart only the incomplete model round while action
ledger and normal tool deduplication continue to protect already completed side
effects.

The parent scheduler runs children in bounded waves. After each wave it discovers
new dynamic children, emits lifecycle events, executes them under the same
concurrency limit, and does not synthesize the parent answer until the task tree
is stable. The live UI can send instructions, pause, resume, cancel, or dynamically
add a child without receiving or choosing authority fields.

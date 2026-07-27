# Long-term memory

Bigbox uses two complementary local stores:

- `memory/data/` is the authoritative audit and thread store. It remains usable
  when MemPalace is missing or unhealthy.
- MemPalace is an isolated retrieval sidecar. It owns verbatim drawers,
  semantic indexes, the L0/L1 wake-up story, and L3 scoped search.

## Personal sidecar setup

Create a dedicated environment so ChromaDB and embedding dependencies do not
enter the Bigbox/PyInstaller environment:

```powershell
py -3.13 -m venv .mempalace-venv
.mempalace-venv\Scripts\python.exe -m pip install "mempalace>=3.3,<4.0"
.mempalace-venv\Scripts\mempalace.exe init memory\mempalace_inbox --yes --no-llm
```

Configure Bigbox:

```dotenv
MEMORY_BACKEND=mempalace
MEMPALACE_WING=bigbox-personal
MEMPALACE_PYTHON=.mempalace-venv/Scripts/python.exe
MEMPALACE_COMMAND=.mempalace-venv/Scripts/mempalace.exe
MEMPALACE_BACKGROUND_INGEST=true
```

When the environment is named `.mempalace-venv` in the project root, Bigbox
discovers its Python and CLI automatically. Explicit environment variables take
priority and are recommended for packaged deployments.

`MEMPALACE_PYTHON` runs `mempalace_bridge.py` in the isolated environment for
structured MemoryStack reads. `MEMPALACE_COMMAND` mines completed conversations.

## Write and recovery flow

Every completed turn is first appended to `memory/data/conversations.jsonl`.
A verbatim Markdown transcript and atomic JSON event are then written to:

```text
memory/mempalace_inbox/
memory/mempalace_outbox/
```

The background worker mines pending events without delaying the response.
Events move through `pending -> processing -> completed`; failures remain
`failed` and are retried by the next drain. Stable source filenames make mining
idempotent.

Application startup automatically resumes `pending`, interrupted `processing`,
and `failed` events. Configuration reload and application shutdown wait for the
active worker for at most `MEMPALACE_SHUTDOWN_TIMEOUT_SECONDS`; unfinished work
stays durable and is resumed on the next startup. The worker exits after the
queue is empty and does not need to remain alive permanently.

`GET /api/status` exposes availability, queue counts, and the last successful
sync time under `memory_details`. It also reports worker running/closing state
and the latest failed-event error.

## Read flow

- L0/L1: `MemoryStack.wake_up()` is cached and bounded by
  `MEMPALACE_WAKE_UP_MAX_CHARACTERS`.
- L3: task queries search the single `bigbox-personal` wing. MemPalace assigns
  topical rooms while mining; Agent names are retained as caller provenance,
  not incorrectly treated as room names.
- Search results preserve wing, room, source file, similarity, and layer fields.

Runtime data may contain private conversation content. Back it up if important,
do not commit it, and never store credentials in memory.

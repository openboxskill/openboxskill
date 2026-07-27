# MemPalace Sidecar Integration Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Upgrade Bigbox's personal long-term memory to use an isolated MemPalace sidecar with durable asynchronous ingestion, layered recall, diagnostics, and safe local fallback.

**Architecture:** Bigbox remains authoritative for thread state and audit history. Completed turns are written to a durable file outbox and mined by an isolated MemPalace command outside the request path; reads use L0/L1 wake-up context plus scoped semantic search, with all failures degrading to local-only operation.

**Tech Stack:** Python 3.11+, JSON/JSONL, subprocess, background threads, MemPalace 3.3 CLI/Python bridge, pytest.

---

### Task 1: Define sidecar configuration and diagnostics

**Files:**
- Modify: `config/settings.py`
- Modify: `memory/memory.py`
- Test: `tests/test_mempalace.py`

**Steps:**
1. Add failing tests for sidecar health states and backend diagnostics.
2. Run `python -m pytest tests/test_mempalace.py -q` and confirm failure.
3. Add command, timeout, background-ingest, and wake-up settings.
4. Expose structured memory diagnostics without breaking `backend_name`.
5. Re-run the focused tests.

### Task 2: Add durable asynchronous outbox

**Files:**
- Modify: `memory/mempalace.py`
- Test: `tests/test_mempalace.py`

**Steps:**
1. Add failing tests proving archive creates a stable event and retries survive failures.
2. Run the focused test and confirm failure.
3. Implement atomic event files with `pending`, `processing`, `completed`, and `failed` states.
4. Implement a single daemon drain trigger and a synchronous drain method for tests and maintenance.
5. Verify duplicate drains do not remine completed events.

### Task 3: Use the MemPalace memory stack

**Files:**
- Create: `memory/mempalace_bridge.py`
- Modify: `memory/mempalace.py`
- Modify: `context/models.py`
- Modify: `context/engine.py`
- Test: `tests/test_mempalace.py`
- Test: `tests/test_context_engine.py`

**Steps:**
1. Add failing tests for wake-up context and provenance-preserving scoped search.
2. Implement a JSON bridge with `status`, `wake_up`, and `search` operations using `MemoryStack`.
3. Invoke the bridge through a configurable Python executable so MemPalace stays outside Bigbox's package environment.
4. Load bounded L0/L1 context and L3 search results independently.
5. Render source metadata into the context bundle and re-run focused tests.

### Task 4: Document operation and verify regression safety

**Files:**
- Modify: `memory/README.md`
- Modify: `docs/plans/2026-07-26-mempalace-integration-design.md`
- Modify: `README.md`

**Steps:**
1. Document isolated installation, initialization, configuration, health states, and recovery.
2. Run `python -m pytest tests/test_mempalace.py tests/test_context_engine.py tests/test_graph.py tests/test_web.py -q`.
3. Run `python -m pytest -q`.
4. Run `python -m compileall memory context config core`.
5. Record any environment limitations; this workspace has no Git metadata, so commits are not available.

# Session Fork and Safe Delete Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Complete Codex-style Bigbox task management with durable local session forks and guarded permanent deletion.

**Architecture:** `SessionStore` remains authoritative for mutable conversation state. Forking creates a new atomic Session JSON snapshot with explicit parent provenance while leaving JSONL and MemPalace audit history unchanged; deletion requires an archived, idle session and removes only that mutable Session document.

**Tech Stack:** Python 3.13, FastAPI, atomic JSON, vanilla JavaScript/CSS, pytest.

---

### Task 1: Add SessionStore fork semantics

**Files:**
- Modify: `context/session_store.py`
- Test: `tests/test_session_store.py`

1. Add failing tests for snapshot independence, parent provenance, reset pin/archive state, destination collision, and missing source.
2. Run the focused tests and confirm failure.
3. Add `fork(source_thread_id, destination_thread_id, title=None)` under the existing lock with an atomic destination write.
4. Re-run the focused tests.

### Task 2: Add guarded fork and delete APIs

**Files:**
- Modify: `web/schemas.py`
- Modify: `web/routes/mobile.py`
- Test: `tests/test_web.py`
- Test: `tests/test_web_structure.py`

1. Add failing tests for successful fork, missing/colliding thread IDs, deletion without archive, active/queued deletion conflicts, and successful archived deletion.
2. Add `POST /api/sessions/{thread_id}/fork` with a client-generated destination ID and optional title.
3. Harden `DELETE /api/sessions/{thread_id}` so only archived, idle sessions are deleted.
4. Run focused API tests.

### Task 3: Add fork and permanent-delete UI

**Files:**
- Modify: `web/static/app.js`
- Modify: `web/static/styles.css`
- Test: `tests/test_frontend_capability_center.py`

1. Add a fork action to active tasks and a destructive delete action only to archived tasks.
2. On fork success, reload history and open the new thread; on delete success, remain in the archived view and refresh it.
3. Require explicit browser confirmation with wording that distinguishes Session deletion from retained audit history.
4. Run static UI tests.

### Task 4: Verify behavior and compatibility

**Files:**
- Modify: `README.md`

1. Document fork provenance and safe-delete boundaries.
2. Run the focused suite, Ruff, compileall, JavaScript syntax, and `git diff --check`.
3. Run the full pytest suite.
4. Use an isolated local Uvicorn process and browser to verify fork switching, independent rename, archive, and permanent delete.
5. Do not commit unless requested.

# Codex-Style Session Management Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Manage Bigbox project conversations like Codex tasks with durable titles, pinning, archiving, restoration, search, and project grouping.

**Architecture:** Keep `SessionStore` JSON documents as the authoritative conversation source and add a backward-compatible `metadata` object to each document. Expose metadata mutations through local authenticated FastAPI routes, enrich `/api/history` from SessionStore, and render task actions in the existing project-grouped sidebar without changing message or MemPalace audit semantics.

**Tech Stack:** Python 3.13, FastAPI, atomic JSON files, vanilla JavaScript/CSS, pytest.

---

### Task 1: Add backward-compatible session metadata

**Files:**
- Modify: `context/session_store.py`
- Test: `tests/test_session_store.py`

**Step 1:** Add failing tests proving legacy JSON loads with default `title`, `pinned`, `archived`, `created_at`, and `updated_at` metadata and that ordinary message saves preserve metadata.

**Step 2:** Run `python -m pytest -q tests/test_session_store.py` and confirm the new assertions fail.

**Step 3:** Add `update_metadata(thread_id, *, title=None, pinned=None, archived=None)` under the existing store lock. Trim titles, reject empty or over-120-character titles, preserve `created_at`, and update `updated_at` atomically.

**Step 4:** Make new-session defaults and `_save_unlocked` preserve the metadata object without changing messages, state, or summary.

**Step 5:** Re-run `python -m pytest -q tests/test_session_store.py` and confirm it passes.

### Task 2: Add task-management APIs

**Files:**
- Modify: `web/schemas.py`
- Modify: `web/routes/mobile.py`
- Test: `tests/test_web.py`
- Test: `tests/test_web_structure.py`

**Step 1:** Add failing endpoint tests for rename, pin/unpin, archive/restore, invalid titles, and missing sessions.

**Step 2:** Run the focused tests and confirm the new cases fail with missing routes.

**Step 3:** Add a typed metadata patch request and `PATCH /api/sessions/{thread_id}`. Reject archive requests while that thread has an active run or queued messages; otherwise delegate to `SessionStore.update_metadata`.

**Step 4:** Extend `GET /api/history` with `include_archived=false`, merge session metadata into each item, omit archived tasks by default, and sort pinned tasks first then by latest activity. Preserve unthreaded audit records.

**Step 5:** Re-run `python -m pytest -q tests/test_web.py tests/test_web_structure.py`.

### Task 3: Add Codex-style sidebar controls

**Files:**
- Modify: `web/static/index.html`
- Modify: `web/static/app.js`
- Modify: `web/static/styles.css`
- Test: `tests/test_frontend_capability_center.py` or a new focused static-UI test

**Step 1:** Add failing static assertions for an archived-task toggle and accessible rename, pin, and archive controls.

**Step 2:** Add a compact task overflow menu to each history item. Keep the task title button responsible only for switching conversations so action clicks cannot accidentally open a task.

**Step 3:** Implement inline rename, pin/unpin, archive, and restore through the PATCH endpoint. Add an “Archived” view and keep normal project groups free of archived tasks.

**Step 4:** Use metadata titles when present; otherwise derive the current title from the latest user input. Preserve existing project grouping and session search.

**Step 5:** Run the focused frontend/static tests.

### Task 4: Verify compatibility and document behavior

**Files:**
- Modify: `README.md`

**Step 1:** Document local task metadata, archive semantics, and the distinction between archived SessionStore state and append-only JSONL/MemPalace audit history.

**Step 2:** Run `python -m pytest -q tests/test_session_store.py tests/test_web.py tests/test_web_structure.py`.

**Step 3:** Run `python -m ruff check context/session_store.py web/routes/mobile.py web/schemas.py tests/test_session_store.py tests/test_web.py` and `git diff --check`.

**Step 4:** Start the local Web Console and manually verify new task, rename, pin, archive, archived view, restore, project switching, refresh persistence, and mobile-thread compatibility.

**Step 5:** Review `git diff --` only for the named files so the pre-existing quote, withdraw, queue, and UI work remains intact. Do not commit unless the user requests it.

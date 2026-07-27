# Context Engine v0.2 Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Build a persistent, budgeted context system for multi-turn Bigbox conversations.

**Architecture:** Add a Context Engine between AG-UI/LangGraph and specialist Agents. It assembles a typed bundle from session messages, user profile, task state, long-term memory, local knowledge, and tool context, then renders only the highest-priority content within a configurable character budget.

**Tech Stack:** Python 3.11+, dataclasses, local JSON session storage, LangGraph, AG-UI, MemPalace adapter.

---

### Task 1: Context models and budget policy

**Files:**
- Create: `context/models.py`
- Create: `context/engine.py`
- Test: `tests/test_context_engine.py`

1. Write tests for layer ordering, recent-message limits, and hard character budgets.
2. Implement `ContextBundle`, `ContextStats`, and deterministic rendering.
3. Run `python -m pytest tests/test_context_engine.py -q`.

### Task 2: Persistent thread sessions

**Files:**
- Create: `context/session_store.py`
- Test: `tests/test_session_store.py`

1. Test round-trip persistence and unsafe thread ID handling.
2. Store one JSON document per thread under `memory/data/sessions`.
3. Use atomic replacement and a process lock.

### Task 3: LangGraph integration

**Files:**
- Modify: `core/graph.py`
- Modify: `core/agent.py`
- Modify: `memory/memory.py`

1. Assemble context after routing and before specialist execution.
2. Pass one rendered context block to the model.
3. Persist user/assistant turns and thread ID after successful completion.

### Task 4: AG-UI and diagnostics

**Files:**
- Modify: `web/app.py`
- Modify: `web/static/app.js`
- Modify: `web/static/index.html`

1. Use AG-UI `threadId` as the persistent session key.
2. Emit context statistics in `STATE_SNAPSHOT`.
3. Restore complete thread messages through a session API.

### Task 5: Verification and documentation

**Files:**
- Modify: `README.md`
- Modify: `.env.example`

1. Document context layers and configuration.
2. Run full pytest, Ruff, compileall, and JavaScript syntax checks.
3. Verify a two-turn follow-up and a page reload.

# Autonomous Agent Workflow Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Upgrade Bigbox from one-shot routing to a bounded autonomous plan, execute, verify, retry, and finalize workflow.

**Architecture:** Extend the current LangGraph state with deterministic planning and verification nodes. Preserve the existing specialist Agents and tool loop, add structured execution evidence, and expose lifecycle state through AG-UI.

**Tech Stack:** Python 3.11+, LangGraph, LangChain, FastAPI, AG-UI SSE, vanilla JavaScript, pytest, PyInstaller.

---

### Task 1: Autonomous planning and verification

**Files:**
- Create: `core/autonomy.py`
- Test: `tests/test_autonomy.py`

1. Write tests for coding, automation and conversational plans.
2. Write tests for successful evidence, retryable tool failure and exhausted retries.
3. Implement deterministic plan and verification functions.
4. Run `python -m pytest tests/test_autonomy.py -q`.

### Task 2: Structured tool evidence

**Files:**
- Modify: `core/agent.py`
- Modify: `tools/file_tool.py`
- Modify: `tools/workspace_tool.py`
- Test: `tests/test_agent_tools.py`

1. Test structured tool traces and safe deletion.
2. Record tool call status, duration and summarized output.
3. Add exact-target deletion within authorized roots.
4. Scrub credential variables from generic command environments.
5. Run focused tool tests.

### Task 3: LangGraph execution loop

**Files:**
- Modify: `core/graph.py`
- Test: `tests/test_graph.py`

1. Test plan and verification state on normal runs.
2. Test retry routing and bounded termination.
3. Add planner, verifier and finalizer nodes.
4. Preserve existing response fields and persistence behavior.
5. Run graph tests.

### Task 4: AG-UI lifecycle

**Files:**
- Modify: `web/app.py`
- Modify: `web/static/index.html`
- Modify: `web/static/app.js`
- Test: `tests/test_web.py`

1. Emit and render planning, execution and verification lifecycle steps.
2. Keep routing and final text events backward compatible.
3. Run web and frontend tests.

### Task 5: Release

1. Run `python -m pytest -q`.
2. Build with `Bigbox-AI-Agent.spec`.
3. Preserve `.env`, memory, logs and editable Agent Markdown files.
4. Replace the existing release executable and restart it.
5. Verify health, workflow response shape and desktop shortcut target.


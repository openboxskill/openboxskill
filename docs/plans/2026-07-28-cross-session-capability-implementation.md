# Cross-Session Capability Persistence Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Make trusted user-installed Skills available to every Bigbox conversation and persist their enabled state across application restarts.

**Architecture:** Extend the user-level Skill discovery roots, then translate only explicitly supported Skills into LangChain tools through a fail-closed adapter layer. Rebuild the cached runtime after a Skill toggle so the shared global catalog changes immediately while per-run grants remain least-privilege.

**Tech Stack:** Python 3.13, LangChain StructuredTool, FastAPI, pytest, Node.js Skill scripts

---

### Task 1: Discover Cursor Skills

**Files:**
- Modify: `capabilities/manager.py`
- Test: `tests/test_capabilities.py`

**Step 1: Write the failing test**

Add a test that patches the user home, creates `.cursor/skills/fetch-wechat-article/SKILL.md`, constructs a default `CapabilityManager`, and asserts the Skill is discovered.

**Step 2: Run test to verify it fails**

Run:

```text
python -m pytest -q tests/test_capabilities.py
```

Expected: the Cursor Skill discovery assertion fails.

**Step 3: Implement the minimal discovery change**

Add `Path.home() / ".cursor" / "skills"` to the default roots. Add an `enabled_skills()` helper that returns the enabled records from the persisted snapshot.

**Step 4: Run the test**

Expected: `tests/test_capabilities.py` passes.

### Task 2: Add a Fail-Closed WeChat Skill Adapter

**Files:**
- Create: `tools/skill_bridge.py`
- Test: `tests/test_skill_bridge.py`

**Step 1: Write failing adapter tests**

Cover enabled discovery, persisted disable, URL validation, output-format validation, command argument construction, bounded output, missing Node, process failure, and timeout.

**Step 2: Run test to verify it fails**

Run:

```text
python -m pytest -q tests/test_skill_bridge.py
```

Expected: import failure because the bridge does not exist.

**Step 3: Implement the adapter**

Implement `build_skill_tools(capability_manager, runner=subprocess.run, node_executable=None)`. Register `fetch_wechat_article` only when the trusted Skill is enabled and its fixed entrypoint exists. Validate URL and format before invoking Node with `shell=False`.

**Step 4: Run the adapter tests**

Expected: all bridge tests pass.

### Task 3: Wire Skills Into the Shared Runtime

**Files:**
- Modify: `core/graph.py`
- Modify: `web/routes/assets.py`
- Test: `tests/test_graph.py`
- Test: `tests/test_web.py`

**Step 1: Write failing integration tests**

Assert the runtime capability catalog includes a bridge-generated tool and that toggling a Skill calls `RuntimeContainer.reset()`.

**Step 2: Run focused tests**

Run:

```text
python -m pytest -q tests/test_graph.py tests/test_web.py
```

Expected: the new integration assertions fail.

**Step 3: Wire the bridge and reset**

Append Skill tools to `agent_tools` before Agent construction. Make the Skill toggle endpoint asynchronous and reset the cached runtime after persistence succeeds.

**Step 4: Run focused tests**

Expected: graph and web tests pass.

### Task 4: Verify Cross-Session and Restart Semantics

**Files:**
- Modify: `tests/test_skill_bridge.py`
- Modify: `README.md`

**Step 1: Add the regression scenario**

Create two logical thread IDs against the same runtime and assert both catalogs contain the installed tool. Recreate `CapabilityManager` from the same config path and assert the enabled state persists.

**Step 2: Run the capability suite**

Run:

```text
python -m pytest -q tests/test_capabilities.py tests/test_skill_bridge.py tests/test_graph.py tests/test_web.py
```

Expected: all tests pass.

**Step 3: Update user documentation**

Document user-level Skill roots, trusted executable adapters, global enabled state, immediate runtime refresh, and per-run `allowed_tools`.

**Step 4: Run full verification**

Run:

```text
python -m pytest -q
python -m compileall -q core capabilities tools web tests
```

Expected: all tests pass and compileall exits successfully.

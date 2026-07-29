# Core Boundary Refactor Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Clarify routing, execution, safety, and observability boundaries without breaking existing imports or runtime behavior.

**Architecture:** Introduce focused `core` subpackages while retaining compatibility modules for callers that still import the old paths. Split routing policy from LLM adaptation, replace duplicated active-subtask state fields with one structured slice, and make workspace file discovery skip generated content by default.

**Tech Stack:** Python 3.11+, LangGraph, LangChain `BaseTool`, Pydantic, pytest, Ruff.

---

### Task 1: Split routing responsibilities

**Files:**
- Create: `core/routing/models.py`
- Create: `core/routing/policy.py`
- Create: `core/routing/adaptive.py`
- Create: `core/routing/__init__.py`
- Modify: `core/router.py`
- Test: `tests/test_router.py`
- Test: `tests/test_adaptive_router.py`

**Step 1: Write failing tests**

Add tests proving that English follow-up markers work, callers can inject custom
markers, and the new `core.routing` imports expose the existing public API.

**Step 2: Run tests to verify they fail**

Run:

```powershell
python -m pytest tests/test_router.py tests/test_adaptive_router.py -q
```

Expected: failures for missing configurable follow-up policy and package exports.

**Step 3: Implement the split**

Move route data models into `models.py`, deterministic keyword and follow-up
policy into `policy.py`, and structured LLM routing into `adaptive.py`.
Keep `core/router.py` as a documented compatibility re-export.

**Step 4: Run tests to verify they pass**

Run the same pytest command. Expected: all selected tests pass.

### Task 2: Replace duplicated active-subtask fields

**Files:**
- Modify: `core/graph.py`
- Test: `tests/test_graph.py`
- Test: `tests/test_graph_orchestration.py`

**Step 1: Write failing state-shape assertions**

Assert that subtask execution uses one `active_subtask` mapping and that the four
legacy `active_*` keys are absent from completed state.

**Step 2: Run orchestration tests to verify they fail**

```powershell
python -m pytest tests/test_graph.py tests/test_graph_orchestration.py -q
```

**Step 3: Implement the minimal state change**

Add an `ActiveSubtaskState` type and replace `active_request`,
`active_task_type`, `active_agent`, and `active_execution_plan` with
`active_subtask`. Update graph nodes and conditional edges to read the slice.

**Step 4: Run graph tests**

Expected: graph and checkpoint-resume tests pass.

### Task 3: Establish core boundary packages

**Files:**
- Create: `core/execution/__init__.py`
- Create: `core/safety/__init__.py`
- Create: `core/observability/__init__.py`
- Modify: affected `core`, `context`, `memory`, `tools`, `usage`, `web`, and eval imports
- Test: `tests/test_web_structure.py`
- Test: existing core tests

**Step 1: Add package-boundary tests**

Assert that canonical imports resolve from `core.execution`, `core.safety`, and
`core.observability`.

**Step 2: Introduce packages with compatibility exports**

Move implementation modules where name conflicts permit it. For broadly used
legacy paths, retain small compatibility re-export modules so third-party code
does not break in version `0.8.x`.

**Step 3: Migrate first-party imports**

Use canonical package paths throughout application code while leaving tests for
legacy paths to guarantee compatibility.

**Step 4: Run import and targeted behavior tests**

Expected: no import cycles and all selected tests pass.

### Task 4: Filter generated files from workspace discovery

**Files:**
- Modify: `tools/file_tool.py`
- Create: `tests/test_file_tool.py`

**Step 1: Write failing tests**

Create a temporary workspace containing normal files, `__pycache__`, `.pyc`,
`release`, `build`, and `dist` content. Assert only source content is listed by
default and an explicit option can include generated files.

**Step 2: Run the test to verify it fails**

```powershell
python -m pytest tests/test_file_tool.py -q
```

**Step 3: Implement directory pruning**

Use `os.walk` so ignored directory names are pruned before traversal. Skip
generated suffixes by default, keep protected-path checks, deterministic sorting,
and retain the existing result limit contract.

**Step 4: Run the test to verify it passes**

Expected: all file tool tests pass.

### Task 5: Document opaque boundaries and verify the repository

**Files:**
- Modify: `README.md`
- Modify: `core/green_bottle.py`

**Step 1: Document package ownership**

Add a concise module map describing routing, execution, safety, observability,
and the compatibility policy.

**Step 2: Explain Little Green Bottle**

Expand the module docstring with its user-visible purpose: diagnostic snapshots
and narrowly scoped repair effects.

**Step 3: Run formatting and full tests**

```powershell
python -m ruff check .
python -m pytest -q
```

Expected: Ruff and the full test suite pass. Any unrelated pre-existing failure
must be reported with its exact test and error.

No Git commit is created unless explicitly requested by the user.

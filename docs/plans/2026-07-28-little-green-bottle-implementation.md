# Little Green Bottle Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Add a production-ready 「小绿瓶」 control beside the Bigbox composer that performs real read-only diagnostics, safe recovery, confirmed temporary Qwen boost, and confirmed knowledge curation.

**Architecture:** A new `GreenBottleService` owns short-lived diagnosis records and temporary boost state while reusing the existing runtime, MemPalace diagnostics, Session store, and Action Ledger. A dedicated FastAPI router exposes diagnose/apply/action endpoints. The browser renders a state-driven SVG bottle and a 2.5-second ritual without treating animation completion as backend completion.

**Tech Stack:** Python 3.11, FastAPI, Pydantic, pytest, vanilla JavaScript, inline SVG, CSS animations, Web Audio API.

---

### Task 1: Green Bottle Domain Service

**Files:**
- Create: `core/green_bottle.py`
- Create: `tests/test_green_bottle.py`

**Step 1: Write the failing diagnosis tests**

Cover:

```python
def test_diagnose_is_read_only_and_reports_local_runtime(tmp_path):
    service, runtime = make_service(tmp_path)
    result = service.diagnose(runtime, thread_id="thread-1")
    assert result["visual_state"] == "healthy"
    assert result["checks"]["provider"]["status"] == "ready"
    assert runtime.memory.add_knowledge_calls == []
```

Also assert that:

- unavailable configured providers become an attention state without exposing keys;
- degraded MemPalace queue counts produce a heal candidate;
- the latest substantive thread messages produce a redacted memory preview;
- diagnosis IDs expire and cannot be reused.

**Step 2: Run the diagnosis tests and verify failure**

Run:

```powershell
python -m pytest tests/test_green_bottle.py -q
```

Expected: FAIL because `core.green_bottle` does not exist.

**Step 3: Implement diagnosis records and health aggregation**

Implement:

```python
class GreenBottleService:
    def diagnose(self, runtime: AgentGraph, *, thread_id: str) -> dict[str, Any]:
        ...

    def expire_boost(self, *, active_runs: bool) -> bool:
        ...
```

The service must:

- use an injectable clock;
- retain only bounded, short-lived diagnosis records;
- inspect provider configuration, memory diagnostics, active runs, pending approvals, and disk space;
- derive deterministic `healthy`, `attention`, or `critical` visual states;
- build a memory preview from the stored summary or latest substantive user/assistant pair;
- never call a mutating method during diagnosis.

**Step 4: Write failing apply and idempotency tests**

Cover:

```python
def test_boost_requires_confirmation_and_expires(tmp_path):
    ...
    with pytest.raises(GreenBottleConfirmationRequired):
        service.apply(runtime, diagnosis_id=diagnosis["id"], effect="boost", confirmed=False)
```

Also test:

- heal only invokes the safe memory resume path;
- confirmed boost changes Qwen reasoning to `xhigh` and records the previous value;
- confirmed memory writes exactly one curated Markdown file;
- repeating the same apply request returns the existing Action Ledger result;
- invalid or expired diagnosis IDs fail without mutation.

**Step 5: Implement effect application**

Use the existing Action Ledger:

```python
record = runtime.action_ledger.prepare(
    run_id=f"green-bottle:{thread_id}",
    tool_call_id=f"{diagnosis_id}:{effect}",
    tool_name=f"green_bottle_{effect}",
    arguments={"diagnosis_id": diagnosis_id, "effect": effect},
    risk_level=risk_level,
    effect_type="runtime" if effect == "boost" else "write",
    grant={"source": "green_bottle", "confirmed": confirmed},
)
```

Only `heal` is automatic. `boost` and `memory` require `confirmed=True`. Mark the ledger action started and succeeded or failed, and return the same succeeded result for duplicate requests.

**Step 6: Run service tests**

Run:

```powershell
python -m pytest tests/test_green_bottle.py -q
```

Expected: PASS.

### Task 2: FastAPI Contract and Runtime Integration

**Files:**
- Modify: `web/schemas.py`
- Create: `web/routes/green_bottle.py`
- Modify: `web/routes/__init__.py`
- Modify: `web/dependencies.py`
- Modify: `web/app.py`
- Modify: `web/routes/chat.py`
- Test: `tests/test_green_bottle.py`

**Step 1: Write failing API tests**

Cover:

```python
response = client.post(
    "/api/green-bottle/diagnose",
    json={"thread_id": "thread-1"},
)
assert response.status_code == 200
assert response.json()["diagnosis_id"]
```

Also verify:

- apply returns HTTP 409 when confirmation is missing;
- confirmed apply returns an `action_id`;
- action lookup returns a sanitized ledger record;
- unknown diagnosis/action IDs return 404;
- responses never contain configured API keys.

**Step 2: Run API tests and verify failure**

Run:

```powershell
python -m pytest tests/test_green_bottle.py -q
```

Expected: FAIL with route not found.

**Step 3: Add schemas and router**

Add:

```python
class GreenBottleDiagnoseRequest(BaseModel):
    thread_id: str = Field(default="desktop", min_length=1, max_length=128)


class GreenBottleApplyRequest(BaseModel):
    diagnosis_id: str = Field(min_length=1, max_length=120)
    effect: Literal["heal", "boost", "memory"]
    confirmed: bool = False
```

Expose:

- `POST /api/green-bottle/diagnose`
- `POST /api/green-bottle/apply`
- `GET /api/green-bottle/actions/{action_id}`

**Step 4: Share one service across routers**

Construct one `GreenBottleService` in `create_app`, store it in `AppServices`, and include the new router.
Before chat and AG-UI runs, reconcile an expired boost. Reset the runtime only when the effort actually
changes and no run is active.

**Step 5: Run API and existing Web tests**

Run:

```powershell
python -m pytest tests/test_green_bottle.py tests/test_web.py -q
```

Expected: PASS.

### Task 3: Bottle Markup and Visual System

**Files:**
- Modify: `web/static/index.html`
- Modify: `web/static/styles.css`
- Create: `tests/test_frontend_green_bottle.py`

**Step 1: Write failing static-contract tests**

Assert the page contains:

```python
assert 'id="green-bottle-trigger"' in html
assert 'aria-label="小绿瓶"' in html
assert 'id="green-bottle-slip"' in html
assert "prefers-reduced-motion" in styles
```

Also require distinct selectors for healthy, attention, critical, diagnosing, boost, and memory-ready
states.

**Step 2: Run static tests and verify failure**

Run:

```powershell
python -m pytest tests/test_frontend_green_bottle.py -q
```

Expected: FAIL because the component is absent.

**Step 3: Add accessible composer markup**

Place a `green-bottle-stage` before the existing submit button. Include:

- one accessible trigger button;
- one compact manual-effect toggle;
- an original inline SVG bottle with a clip-path liquid layer and rune paths;
- an effect menu;
- a status/confirmation card called “药效玉简”;
- a live region for progress announcements.

**Step 4: Implement the cultivation aesthetic**

Use a semi-transparent jade bottle, dark-gold runes, moonbeam, liquid waves, star particles, sprouts,
and a local dimming layer. Keep the rest of the Bigbox composer usable and add a narrow-screen layout.
Under `prefers-reduced-motion: reduce`, remove transforms and particles while preserving state colors and
text.

**Step 5: Run static-contract tests**

Run:

```powershell
python -m pytest tests/test_frontend_green_bottle.py -q
```

Expected: PASS.

### Task 4: Interaction, Confirmation, and Sound

**Files:**
- Modify: `web/static/app.js`
- Test: `tests/test_frontend_green_bottle.py`

**Step 1: Write failing interaction-contract tests**

Assert the script contains:

- `/api/green-bottle/diagnose`;
- `/api/green-bottle/apply`;
- a 2,500 ms minimum ritual;
- `Escape` handling that skips animation without aborting the request;
- long-press effect selection;
- localStorage-backed sound preference;
- Web Audio API creation only from a user gesture;
- automatic apply limited to `heal`.

**Step 2: Run tests and verify failure**

Run:

```powershell
python -m pytest tests/test_frontend_green_bottle.py -q
```

Expected: FAIL on missing interaction strings.

**Step 3: Implement the state-driven ritual**

The click flow is:

```javascript
const [diagnosis] = await Promise.all([
  diagnoseGreenBottle(threadId),
  waitForBottleRitual(2500),
]);
```

If the API is slower, remain in `diagnosing`; do not fake completion. Smart mode may automatically apply
only an enabled `heal` candidate. Boost and memory always render a confirmation action with scope or
preview.

**Step 4: Implement subtle default-on sound**

Generate quiet jade, liquid, and seal cues with Web Audio oscillators and gains. Store only a boolean
preference in localStorage, avoid overlapping sounds, and expose a mute control.

**Step 5: Run frontend tests**

Run:

```powershell
python -m pytest tests/test_frontend_green_bottle.py -q
```

Expected: PASS.

### Task 5: Regression and Visual Verification

**Files:**
- Modify only files needed to fix discovered regressions.

**Step 1: Run targeted tests**

Run:

```powershell
python -m pytest tests/test_green_bottle.py tests/test_frontend_green_bottle.py tests/test_web.py -q
```

Expected: PASS.

**Step 2: Run the repository verification suite**

Run:

```powershell
python -m pytest -q
```

Expected: PASS, or report pre-existing failures with exact evidence.

**Step 3: Run static quality checks**

Run:

```powershell
python -m ruff check core/green_bottle.py web/routes/green_bottle.py web/schemas.py web/app.py web/dependencies.py web/routes/chat.py tests/test_green_bottle.py tests/test_frontend_green_bottle.py
```

Expected: PASS.

**Step 4: Start the local Web app**

Run the app on an available loopback port with local provider and isolated temporary memory, then open the
page in a browser.

**Step 5: Verify the complete flow visually**

Capture and inspect:

1. resting bottle beside the composer;
2. diagnosing ritual;
3. medicine slip with healthy or attention result;
4. manual effect menu and confirmation state;
5. mobile-width layout;
6. reduced-motion behavior.

Fix visual defects before delivery.

**Step 6: Review the final diff**

Confirm only intended files changed, no secrets or generated runtime data were added, and the user's
pre-existing worktree changes remain intact.

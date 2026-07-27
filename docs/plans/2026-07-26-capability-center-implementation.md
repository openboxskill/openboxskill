# Capability Center Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Build a persistent unified control center for models, integrations, Skills, and MCP servers.

**Architecture:** Add a JSON-backed capability repository in the stable per-user application data directory, expose masked FastAPI management endpoints, and extend the existing vanilla HTML/CSS/JavaScript console into a full-screen cultivation-themed control center. Existing model and integration endpoints remain the source of truth for secrets.

**Tech Stack:** Python 3.11+, FastAPI, Pydantic, vanilla JavaScript, CSS, pytest, PyInstaller.

---

### Task 1: Capability repository

**Files:**
- Create: `capabilities/manager.py`
- Create: `capabilities/__init__.py`
- Test: `tests/test_capabilities.py`

1. Write tests for stable JSON persistence, skill discovery, toggles, MCP CRUD, backups, and masked serialization.
2. Run `python -m pytest -q tests/test_capabilities.py` and confirm failure.
3. Implement atomic JSON writes and Skills/MCP management.
4. Run the focused tests and confirm success.

### Task 2: Management API

**Files:**
- Modify: `web/app.py`
- Modify: `tests/test_web.py`

1. Add failing API tests for listing capabilities, toggling a Skill, MCP CRUD, and connection tests.
2. Add Pydantic request models and FastAPI routes.
3. Ensure invalid identifiers and transports return 422/404 without exposing secrets.
4. Run `python -m pytest -q tests/test_web.py`.

### Task 3: Tianji Pavilion interface

**Files:**
- Modify: `web/static/index.html`
- Modify: `web/static/styles.css`
- Modify: `web/static/app.js`
- Test: `tests/test_frontend_capability_center.py`

1. Add a full-screen configuration center and navigation for models, integrations, Skills, MCP, and usage.
2. Reuse the existing model/integration forms inside dedicated panes.
3. Implement Skills filtering/toggles and MCP form/cards/actions.
4. Add responsive, accessible jade-scroll styling and restrained array/cloud motion.
5. Run JavaScript syntax and static regression checks.

### Task 4: Verification and desktop delivery

1. Run focused and full pytest suites.
2. Build with `Bigbox-AI-Agent.spec`.
3. Stop the exact release executable, copy runtime files over the existing release directory, and preserve `.env`, `memory`, and `logs`.
4. Restart the desktop app and verify `/api/health` plus the new capability endpoint.

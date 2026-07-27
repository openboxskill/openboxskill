"""Verify that repository metadata preserves the supported baseline."""

from __future__ import annotations

import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CI_WORKFLOW = ROOT / ".github" / "workflows" / "ci.yml"


def test_project_supports_python_311() -> None:
    """Keep the declared minimum Python version aligned with the CI matrix."""
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))

    assert project["project"]["requires-python"] == ">=3.11"


def test_project_and_runtime_versions_match() -> None:
    """Prevent user-visible API metadata from drifting from the package version."""
    from config.settings import Settings

    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))

    assert project["project"]["version"] == "0.3.0"
    assert Settings(_env_file=None).app_version == project["project"]["version"]


def test_windows_ci_matches_local_baseline_commands() -> None:
    """Keep the required Windows checks synchronized with local verification."""
    workflow = CI_WORKFLOW.read_text(encoding="utf-8")

    assert "runs-on: windows-latest" in workflow
    assert '"3.11"' in workflow
    assert '"3.13"' in workflow
    assert "python -m ruff check ." in workflow
    assert (
        "core agents config memory tools context capabilities web usage evals"
        in workflow
    )
    assert "python -m pytest -q" in workflow


def test_ci_uses_current_hardened_action_contract() -> None:
    """Keep checkout read-only and Linux explicitly non-blocking."""
    workflow = CI_WORKFLOW.read_text(encoding="utf-8")

    assert "permissions:\n  contents: read" in workflow
    assert "actions/checkout@v7" in workflow
    assert "persist-credentials: false" in workflow
    assert "actions/setup-python@v6" in workflow
    assert "runs-on: ubuntu-latest" in workflow
    assert "continue-on-error: true" in workflow

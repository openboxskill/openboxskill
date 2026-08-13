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


def test_project_and_runtime_versions_match(monkeypatch) -> None:
    """Prevent user-visible API metadata from drifting from the package version."""
    from config import version as version_module

    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    monkeypatch.setattr(
        version_module,
        "version",
        lambda _package: project["project"]["version"],
    )

    assert project["project"]["version"] == "0.8.16"
    assert version_module.get_app_version() == project["project"]["version"]


def test_version_falls_back_to_pyproject_when_metadata_is_missing(
    monkeypatch,
) -> None:
    from importlib.metadata import PackageNotFoundError

    from config import version as version_module

    def missing(_package):
        raise PackageNotFoundError

    monkeypatch.setattr(version_module, "version", missing)

    assert version_module.get_app_version() == "0.8.16"


def test_version_has_explicit_last_resort(monkeypatch) -> None:
    from importlib.metadata import PackageNotFoundError

    from config import version as version_module

    def missing(_package):
        raise PackageNotFoundError

    monkeypatch.setattr(version_module, "version", missing)
    monkeypatch.setattr(version_module, "_pyproject_candidates", list)

    assert version_module.get_app_version() == "0+unknown"


def test_windows_ci_matches_local_baseline_commands() -> None:
    """Keep the required Windows checks synchronized with local verification."""
    workflow = CI_WORKFLOW.read_text(encoding="utf-8")

    assert "runs-on: windows-latest" in workflow
    assert '"3.11"' in workflow
    assert '"3.13"' in workflow
    assert "python -m ruff check ." in workflow
    assert (
        "core agents config memory tools context capabilities web usage evals mobile"
        in workflow
    )
    assert "python -m pytest -q" in workflow
    assert "python -m pytest -q mobile/relay/tests" in workflow
    assert "python -m evals.runner --mode rule --strict" in workflow


def test_ci_uses_current_hardened_action_contract() -> None:
    """Keep checkout read-only and Linux explicitly non-blocking."""
    workflow = CI_WORKFLOW.read_text(encoding="utf-8")

    assert "permissions:\n  contents: read" in workflow
    assert "actions/checkout@v7" in workflow
    assert "persist-credentials: false" in workflow
    assert "actions/setup-python@v6" in workflow
    assert "runs-on: ubuntu-latest" in workflow
    assert "continue-on-error: true" in workflow

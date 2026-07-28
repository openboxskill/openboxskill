"""Single runtime version source for development and packaged execution."""

from __future__ import annotations

import sys
import tomllib
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

PACKAGE_NAME = "bigbox-ai-agent"
UNKNOWN_VERSION = "0+unknown"


def _pyproject_candidates() -> list[Path]:
    candidates = [Path(__file__).resolve().parents[1] / "pyproject.toml"]
    bundle_root = getattr(sys, "_MEIPASS", None)
    if bundle_root:
        candidates.append(Path(bundle_root) / "pyproject.toml")
    return candidates


def _development_version() -> str:
    for path in _pyproject_candidates():
        try:
            payload = tomllib.loads(path.read_text(encoding="utf-8"))
            value = str(payload["project"]["version"]).strip()
        except (OSError, KeyError, TypeError, tomllib.TOMLDecodeError):
            continue
        if value:
            return value
    return UNKNOWN_VERSION


def get_app_version() -> str:
    """Prefer bundled/source pyproject, then installed metadata, then unknown."""
    development = _development_version()
    if development != UNKNOWN_VERSION:
        return development
    try:
        return version(PACKAGE_NAME)
    except PackageNotFoundError:
        return UNKNOWN_VERSION


APP_VERSION = get_app_version()

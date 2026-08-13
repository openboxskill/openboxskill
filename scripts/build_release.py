"""Build and verify one versioned Windows release without publishing it."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from config.version import APP_VERSION

SPEC = ROOT / "Bigbox-AI-Agent.spec"
RELEASE_ROOT = ROOT / "release"


def _run(
    arguments: list[str],
    *,
    timeout: float | None = None,
    capture: bool = False,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        arguments,
        cwd=ROOT,
        check=True,
        text=True,
        timeout=timeout,
        capture_output=capture,
        env=env,
    )


def git_sha() -> str:
    return _run(
        ["git", "rev-parse", "HEAD"],
        capture=True,
    ).stdout.strip()


def assert_clean_worktree() -> None:
    status = _run(
        ["git", "status", "--porcelain"],
        capture=True,
    ).stdout.strip()
    if status:
        raise RuntimeError(
            "Release build requires a clean worktree; commit, stash, "
            "or remove every listed change first.\n"
            f"{status}"
        )


def verify_source() -> None:
    commands = [
        [sys.executable, "-m", "pytest", "-q"],
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "mobile/relay/tests",
        ],
        [
            sys.executable,
            "-m",
            "evals.runner",
            "--mode",
            "rule",
            "--strict",
        ],
        [sys.executable, "-m", "ruff", "check", "."],
        [
            sys.executable,
            "-m",
            "compileall",
            "-q",
            "core",
            "agents",
            "config",
            "memory",
            "tools",
            "context",
            "capabilities",
            "web",
            "usage",
            "evals",
            "mobile",
        ],
    ]
    for command in commands:
        _run(command)


def _replace_with_retry(source: Path, target: Path, *, attempts: int = 8) -> None:
    """Rename a completed build despite short-lived Windows scanner locks."""
    for attempt in range(attempts):
        try:
            source.replace(target)
            return
        except PermissionError:
            if attempt == attempts - 1:
                raise
            time.sleep(0.25 * (attempt + 1))


def build_pyinstaller() -> Path:
    artifact = RELEASE_ROOT / f"Bigbox-AI-Agent-{APP_VERSION}"
    if artifact.exists():
        raise FileExistsError(
            f"Release artifact already exists: {artifact}"
        )
    work = RELEASE_ROOT / f".work-{APP_VERSION}"
    dist = RELEASE_ROOT / f".dist-{APP_VERSION}"
    if work.exists() or dist.exists():
        raise FileExistsError(
            "Release scratch directory already exists; inspect it before retrying"
        )
    RELEASE_ROOT.mkdir(parents=True, exist_ok=True)
    _run(
        [
            sys.executable,
            "-m",
            "PyInstaller",
            "--noconfirm",
            "--clean",
            "--workpath",
            str(work),
            "--distpath",
            str(dist),
            str(SPEC),
        ],
        timeout=900,
    )
    built = dist / artifact.name
    if not built.is_dir():
        raise RuntimeError(f"PyInstaller output is missing: {built}")
    _replace_with_retry(built, artifact)
    dist.rmdir()
    shutil.rmtree(work)
    return artifact


def smoke_test(artifact: Path) -> None:
    executable = artifact / f"{artifact.name}.exe"
    if not executable.is_file():
        raise RuntimeError(f"Packaged executable is missing: {executable}")
    with tempfile.TemporaryDirectory(prefix="bigbox-release-smoke-") as temporary:
        runtime_root = Path(temporary).resolve()
        report = runtime_root / "runtime-settings.json"
        smoke_env = os.environ.copy()
        smoke_env.update(
            {
                "ENABLE_MCP_TOOLS": "false",
                "MEMORY_BACKEND": "local",
                "KNOWLEDGE_VECTOR_ENABLED": "false",
                "LLM_PROVIDER": "local",
                "BIGBOX_MEMORY_DIR": str(runtime_root / "memory"),
                "USAGE_LOG_PATH": str(runtime_root / "usage.jsonl"),
                "AGENT_WORKSPACE": str(ROOT),
            }
        )
        _run(
            [
                str(executable),
                "--runtime-smoke-report",
                str(report),
                "--once",
                "只回复 release-smoke",
            ],
            timeout=180,
            capture=True,
            env=smoke_env,
        )
        actual = json.loads(report.read_text(encoding="utf-8"))
        expected = {
            "app_version": APP_VERSION,
            "llm_provider": "local",
            "active_provider": "local",
            "memory_backend": "local",
            "knowledge_vector_enabled": False,
            "enable_mcp_tools": False,
            "bigbox_memory_dir": str((runtime_root / "memory").resolve()),
        }
        if actual != expected:
            raise RuntimeError(
                "Packaged runtime ignored release smoke settings: "
                f"expected={expected!r}, actual={actual!r}"
            )


def file_manifest(artifact: Path, commit: str) -> dict[str, Any]:
    files = []
    for path in sorted(item for item in artifact.rglob("*") if item.is_file()):
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        files.append(
            {
                "path": path.relative_to(artifact).as_posix(),
                "size": path.stat().st_size,
                "sha256": digest.hexdigest(),
            }
        )
    return {
        "schema_version": 1,
        "artifact": artifact.name,
        "version": APP_VERSION,
        "build_timestamp": datetime.now(UTC).isoformat(),
        "git_sha": commit,
        "python_version": platform.python_version(),
        "files": files,
    }


def write_manifest(artifact: Path, commit: str) -> Path:
    target = RELEASE_ROOT / f"{artifact.name}.MANIFEST.json"
    target.write_text(
        json.dumps(
            file_manifest(artifact, commit),
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    return target


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Build a checked local Bigbox release",
    )
    parser.add_argument(
        "--skip-source-verification",
        action="store_true",
        help="Skip pytest/Ruff/compileall only when they already passed in this commit",
    )
    args = parser.parse_args()

    assert_clean_worktree()
    commit = git_sha()
    if not args.skip_source_verification:
        verify_source()
    artifact = build_pyinstaller()
    smoke_test(artifact)
    manifest = write_manifest(artifact, commit)

    print(f"Release ready: {artifact}")
    print(f"Manifest: {manifest}")
    print("Suggested commands (not executed):")
    print(f'  git tag -a v{APP_VERSION} -m "Bigbox v{APP_VERSION}"')
    print(f"  git push origin HEAD && git push origin v{APP_VERSION}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

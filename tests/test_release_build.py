"""Release packaging contracts that should fail before a broken handoff."""

from __future__ import annotations

import hashlib
import json
import re
import tomllib
from pathlib import Path
from unittest.mock import Mock

from scripts import build_release

ROOT = Path(__file__).resolve().parents[1]


def test_current_cli_is_packaged_without_reviving_legacy_prototype() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))

    assert project["project"]["scripts"] == {"bigbox-agent": "main:main"}
    assert not list((ROOT / "src" / "bigbox_agent").glob("*.py"))
    assert (ROOT / "archive" / "bigbox_agent_v0" / "README.md").is_file()
    assert project["tool"]["pytest"]["ini_options"]["testpaths"] == [
        "tests",
        "mobile/relay/tests",
    ]


def test_pyinstaller_artifact_is_versioned_and_bundles_version_source() -> None:
    spec = (ROOT / "Bigbox-AI-Agent.spec").read_text(encoding="utf-8")

    assert 'artifact_name = f"Bigbox-AI-Agent-{APP_VERSION}"' in spec
    assert '("pyproject.toml", ".")' in spec
    assert '"tiktoken_ext.openai_public"' in spec
    assert "name=artifact_name" in spec


def test_release_package_excludes_private_knowledge_notes() -> None:
    spec = (ROOT / "Bigbox-AI-Agent.spec").read_text(encoding="utf-8")

    # The whole-directory datas entry leaked gitignored private runtime notes.
    assert '("memory\\\\knowledge", "memory\\\\knowledge")' not in spec
    match = re.search(r'_PRIVATE_NOTE = re\.compile\(r"(.+)"\)', spec)
    assert match is not None
    pattern = re.compile(match.group(1))
    assert pattern.match("20260726T165310565998Z-ff6ea35d-手机记录.md")
    assert pattern.match("20260729T074839791228Z-55c5bef1-green-bottle.md")
    assert not pattern.match("INDEX.md")
    assert not pattern.match("architecture.md")


def test_first_run_guide_matches_current_release() -> None:
    guide = (ROOT / "release-assets" / "首次启动说明.txt").read_text(
        encoding="utf-8"
    )

    assert f"Bigbox AI Agent v{build_release.APP_VERSION}" in guide
    assert f"Bigbox-AI-Agent-{build_release.APP_VERSION}.exe" in guide
    assert "desktop-startup.log" in guide


def test_smoke_test_is_deterministic_and_offline(
    tmp_path: Path,
    monkeypatch,
) -> None:
    artifact = tmp_path / f"Bigbox-AI-Agent-{build_release.APP_VERSION}"
    artifact.mkdir()
    (artifact / f"{artifact.name}.exe").write_bytes(b"binary")
    observed = {}

    def fake_run(arguments, **kwargs):
        observed["arguments"] = arguments
        observed["kwargs"] = kwargs
        report = Path(arguments[arguments.index("--runtime-smoke-report") + 1])
        runtime_root = Path(kwargs["env"]["BIGBOX_MEMORY_DIR"]).parent
        report.write_text(
            json.dumps(
                {
                    "app_version": build_release.APP_VERSION,
                    "llm_provider": "local",
                    "active_provider": "local",
                    "memory_backend": "local",
                    "knowledge_vector_enabled": False,
                    "enable_mcp_tools": False,
                    "bigbox_memory_dir": str(
                        (runtime_root / "memory").resolve()
                    ),
                }
            ),
            encoding="utf-8",
        )

    monkeypatch.setattr(build_release, "_run", fake_run)

    build_release.smoke_test(artifact)

    assert observed["arguments"][-2:] == ["--once", "只回复 release-smoke"]
    assert observed["kwargs"]["env"]["LLM_PROVIDER"] == "local"
    assert observed["kwargs"]["env"]["ENABLE_MCP_TOOLS"] == "false"
    assert observed["kwargs"]["env"]["MEMORY_BACKEND"] == "local"
    assert observed["kwargs"]["env"]["KNOWLEDGE_VECTOR_ENABLED"] == "false"


def test_manifest_records_relative_paths_sizes_and_hashes(
    tmp_path: Path,
    monkeypatch,
) -> None:
    artifact = tmp_path / "Bigbox-AI-Agent-0.8.0"
    nested = artifact / "_internal"
    nested.mkdir(parents=True)
    payload = b"release-contract"
    target = nested / "payload.bin"
    target.write_bytes(payload)
    monkeypatch.setattr(build_release, "APP_VERSION", "0.8.0")

    manifest = build_release.file_manifest(artifact, "a" * 40)

    assert manifest["schema_version"] == 1
    assert manifest["artifact"] == artifact.name
    assert manifest["version"] == "0.8.0"
    assert manifest["git_sha"] == "a" * 40
    assert manifest["files"] == [
        {
            "path": "_internal/payload.bin",
            "size": len(payload),
            "sha256": hashlib.sha256(payload).hexdigest(),
        }
    ]


def test_written_manifest_is_valid_json(tmp_path: Path, monkeypatch) -> None:
    artifact = tmp_path / "Bigbox-AI-Agent-0.8.0"
    artifact.mkdir()
    (artifact / "app.exe").write_bytes(b"binary")
    monkeypatch.setattr(build_release, "RELEASE_ROOT", tmp_path)

    path = build_release.write_manifest(artifact, "b" * 40)
    payload = json.loads(path.read_text(encoding="utf-8"))

    assert path.name == "Bigbox-AI-Agent-0.8.0.MANIFEST.json"
    assert payload["files"][0]["path"] == "app.exe"


def test_release_directory_move_retries_transient_windows_denial(
    tmp_path: Path,
    monkeypatch,
) -> None:
    target = tmp_path / "target"
    source = Mock()
    source.replace.side_effect = [PermissionError("busy"), target]

    monkeypatch.setattr(build_release.time, "sleep", lambda seconds: None)

    build_release._replace_with_retry(source, target)

    assert source.replace.call_count == 2

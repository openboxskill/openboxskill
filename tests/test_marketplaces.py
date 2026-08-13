import base64
import hashlib
import io
import json
import shutil
import subprocess
import tarfile
from pathlib import Path

import pytest

from capabilities.manager import CapabilityManager
from capabilities.marketplaces import MarketplaceManager
from capabilities.plugins import PluginError


def _plugin_files(root: Path, name: str = "remote-plugin", version: str = "1.2.3") -> None:
    manifest = root / ".codex-plugin"
    skill = root / "skills" / "remote"
    manifest.mkdir(parents=True)
    skill.mkdir(parents=True)
    (manifest / "plugin.json").write_text(
        json.dumps(
            {
                "name": name,
                "version": version,
                "description": "Remote plugin",
                "skills": "./skills/",
            }
        ),
        encoding="utf-8",
    )
    (skill / "SKILL.md").write_text(
        "---\nname: Remote Skill\ndescription: remote\n---\n", encoding="utf-8"
    )


def _marketplace(root: Path, source: dict, name: str = "remote-plugin") -> Path:
    path = root / ".agents" / "plugins" / "marketplace.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "name": "test-market",
                "plugins": [
                    {
                        "name": name,
                        "source": source,
                        "policy": {
                            "installation": "AVAILABLE",
                            "authentication": "ON_INSTALL",
                        },
                        "category": "Testing",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    return path


def _archive(path: Path, *, unsafe: bool = False) -> str:
    with tarfile.open(path, "w:gz") as stream:
        data = json.dumps(
            {
                "name": "remote-plugin",
                "version": "1.2.3",
                "description": "Remote plugin",
                "skills": "./skills/",
            }
        ).encode()
        info = tarfile.TarInfo(
            "../escape" if unsafe else "package/.codex-plugin/plugin.json"
        )
        info.size = len(data)
        stream.addfile(info, io.BytesIO(data))
        if not unsafe:
            skill = b"---\nname: Remote Skill\ndescription: remote\n---\n"
            info = tarfile.TarInfo("package/skills/remote/SKILL.md")
            info.size = len(skill)
            stream.addfile(info, io.BytesIO(skill))
    return "sha512-" + base64.b64encode(hashlib.sha512(path.read_bytes()).digest()).decode()


def test_marketplace_normalizes_git_npm_and_rejects_escaping_sources(tmp_path):
    git_path = _marketplace(
        tmp_path,
        {
            "source": "git-subdir",
            "url": "https://example.test/plugins.git",
            "path": "./plugins/remote-plugin",
            "sha": "a" * 40,
        },
    )
    manager = MarketplaceManager(runtime_workspace=tmp_path, allowed_roots=[tmp_path])
    entry, name = manager.entry(git_path, "remote-plugin")
    assert name == "test-market"
    assert entry["source"]["sha"] == "a" * 40

    npm_path = _marketplace(
        tmp_path,
        {
            "source": "npm",
            "package": "@example/remote-plugin",
            "version": "^1.2.0",
            "registry": "https://registry.example.test",
        },
    )
    npm_entry, _ = manager.entry(npm_path, "remote-plugin")
    assert npm_entry["source"]["package"] == "@example/remote-plugin"

    _marketplace(tmp_path, {"source": "local", "path": "../escape"})
    with pytest.raises(PluginError, match="start with ./"):
        manager.read(git_path)


def test_git_stage_resolves_commit_and_install_persists_provenance(tmp_path):
    sha = "b" * 40

    def runner(argv, cwd):
        if argv[:2] == ["git", "clone"]:
            repository = Path(argv[-1])
            _plugin_files(repository / "plugins" / "remote-plugin")
            (repository / ".git").mkdir()
            return subprocess.CompletedProcess(argv, 0, "", "")
        if "rev-parse" in argv:
            return subprocess.CompletedProcess(argv, 0, sha + "\n", "")
        return subprocess.CompletedProcess(argv, 0, "", "")

    marketplace = _marketplace(
        tmp_path,
        {
            "source": "git-subdir",
            "url": "https://example.test/plugins.git",
            "path": "./plugins/remote-plugin",
            "ref": "main",
        },
    )
    capabilities = CapabilityManager(
        tmp_path / "config" / "capabilities.json",
        skill_roots=[],
        plugin_roots=[],
        managed_plugin_root=tmp_path / "managed",
        runtime_workspace=tmp_path,
    )
    capabilities.marketplace_manager._command_runner = runner
    installed = capabilities.install_marketplace_plugin(
        str(marketplace), "remote-plugin"
    )

    assert installed["trust_status"] == "discovered"
    assert installed["source_receipt"] == {
        "marketplace": "test-market",
        "source_type": "git-subdir",
        "source_locator": "https://example.test/plugins.git",
        "resolved_revision": sha,
        "integrity": f"git:{sha}",
        "installed_at": installed["source_receipt"]["installed_at"],
    }
    assert Path(installed["path"]).is_dir()
    assert not (Path(installed["path"]) / ".git").exists()
    skill = Path(installed["path"]) / "skills" / "remote" / "SKILL.md"
    skill.write_text(skill.read_text(encoding="utf-8") + "modified\n", encoding="utf-8")
    with pytest.raises(PluginError, match="modified after installation"):
        capabilities.install_marketplace_plugin(str(marketplace), "remote-plugin")


def test_npm_stage_verifies_integrity_never_runs_scripts_and_installs(tmp_path):
    archive = tmp_path / "source.tgz"
    integrity = _archive(archive)
    calls = []

    def runner(argv, cwd):
        calls.append(argv)
        if argv[:2] == ["npm", "view"]:
            return subprocess.CompletedProcess(
                argv, 0,
                json.dumps({"version": "1.2.3", "dist.integrity": integrity}), "",
            )
        if argv[:2] == ["npm", "pack"]:
            target = Path(argv[argv.index("--pack-destination") + 1]) / "remote-plugin-1.2.3.tgz"
            shutil.copy2(archive, target)
            return subprocess.CompletedProcess(argv, 0, json.dumps([{"filename": target.name}]), "")
        raise AssertionError(argv)

    marketplace = _marketplace(
        tmp_path,
        {"source": "npm", "package": "remote-plugin", "version": "^1.2.0"},
    )
    capabilities = CapabilityManager(
        tmp_path / "config" / "capabilities.json",
        skill_roots=[], plugin_roots=[],
        managed_plugin_root=tmp_path / "managed", runtime_workspace=tmp_path,
    )
    capabilities.marketplace_manager._command_runner = runner
    installed = capabilities.install_marketplace_plugin(str(marketplace), "remote-plugin")

    assert installed["source_receipt"]["resolved_revision"] == "1.2.3"
    assert installed["source_receipt"]["integrity"] == integrity
    assert any("--ignore-scripts" in argv for argv in calls)
    assert all("install" not in argv for argv in calls)


def test_npm_integrity_mismatch_and_archive_traversal_leave_no_install(tmp_path):
    safe = tmp_path / "safe.tgz"
    _archive(safe)
    unsafe = tmp_path / "unsafe.tgz"
    unsafe_integrity = _archive(unsafe, unsafe=True)

    for archive, reported, message in (
        (safe, "sha512-" + base64.b64encode(b"x" * 64).decode(), "integrity"),
        (unsafe, unsafe_integrity, "unsafe path"),
    ):
        def runner(argv, cwd, archive=archive, reported=reported):
            if argv[:2] == ["npm", "view"]:
                return subprocess.CompletedProcess(
                    argv, 0,
                    json.dumps({"version": "1.2.3", "dist.integrity": reported}), "",
                )
            target = Path(argv[argv.index("--pack-destination") + 1]) / "package.tgz"
            shutil.copy2(archive, target)
            return subprocess.CompletedProcess(argv, 0, json.dumps([{"filename": target.name}]), "")

        marketplace = _marketplace(
            tmp_path,
            {"source": "npm", "package": "remote-plugin", "version": "1.2.3"},
        )
        capabilities = CapabilityManager(
            tmp_path / f"config-{message}" / "capabilities.json",
            skill_roots=[], plugin_roots=[],
            managed_plugin_root=tmp_path / f"managed-{message}", runtime_workspace=tmp_path,
        )
        capabilities.marketplace_manager._command_runner = runner
        with pytest.raises(PluginError, match=message):
            capabilities.install_marketplace_plugin(str(marketplace), "remote-plugin")
        assert not any((tmp_path / f"managed-{message}").iterdir())


def test_marketplace_policy_and_registry_credentials_fail_closed(tmp_path):
    path = _marketplace(
        tmp_path,
        {
            "source": "npm",
            "package": "remote-plugin",
            "registry": "https://user:secret@registry.example.test",
        },
    )
    manager = MarketplaceManager(runtime_workspace=tmp_path, allowed_roots=[tmp_path])
    with pytest.raises(PluginError, match="credential-free"):
        manager.read(path)

    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["plugins"][0]["source"] = {
        "source": "url", "url": "https://example.test/plugin.git"
    }
    payload["plugins"][0]["policy"]["installation"] = "NOT_AVAILABLE"
    path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(PermissionError, match="unavailable"):
        manager.entry(path, "remote-plugin")

    path = _marketplace(
        tmp_path,
        {"source": "url", "url": "http://example.test/plugin.git", "ref": "main"},
    )
    with pytest.raises(PluginError, match="immutable full SHA"):
        manager.read(path)

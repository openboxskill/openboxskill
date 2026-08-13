"""Codex marketplace discovery and supply-chain-safe remote staging."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import urlparse

from capabilities.plugins import MAX_PLUGIN_BYTES, MAX_PLUGIN_ENTRIES, PluginError

MAX_MARKETPLACE_BYTES = 2 * 1024 * 1024
MAX_ARCHIVE_MEMBER_BYTES = 25 * 1024 * 1024
MAX_COMMAND_OUTPUT = 2 * 1024 * 1024
_NPM_PACKAGE = re.compile(r"^(?:@[a-z0-9._-]+/)?[a-z0-9._-]+$")
_GIT_SHA = re.compile(r"^[0-9a-f]{40}$")


@dataclass(frozen=True, slots=True)
class StagedPlugin:
    root: Path
    receipt: dict[str, str]


CommandRunner = Callable[[list[str], Path | None], subprocess.CompletedProcess[str]]


class MarketplaceManager:
    def __init__(
        self,
        *,
        runtime_workspace: str | Path,
        allowed_roots: list[str | Path],
        command_runner: CommandRunner | None = None,
    ) -> None:
        self.runtime_workspace = Path(runtime_workspace).resolve()
        self.allowed_roots = [Path(item).expanduser().resolve() for item in allowed_roots]
        self._command_runner = command_runner or self._run

    def default_paths(self) -> list[Path]:
        return [
            self.runtime_workspace / ".agents" / "plugins" / "marketplace.json",
            self.runtime_workspace / ".claude-plugin" / "marketplace.json",
            Path.home() / ".agents" / "plugins" / "marketplace.json",
        ]

    def discover(self) -> list[dict[str, Any]]:
        results = []
        seen = set()
        for path in self.default_paths():
            resolved = path.expanduser().resolve()
            if resolved in seen or not resolved.is_file():
                continue
            seen.add(resolved)
            try:
                results.append(self.read(resolved))
            except (OSError, ValueError, json.JSONDecodeError, PluginError):
                results.append(
                    {
                        "name": resolved.parent.name,
                        "path": str(resolved),
                        "status": "invalid",
                        "plugins": [],
                    }
                )
        return results

    def read(self, path: str | Path) -> dict[str, Any]:
        resolved = Path(path).expanduser().resolve()
        if not self._authorized_marketplace(resolved):
            raise PermissionError("Marketplace is outside authorized roots")
        if not resolved.is_file() or resolved.stat().st_size > MAX_MARKETPLACE_BYTES:
            raise PluginError("Marketplace file is missing or exceeds safety limits")
        payload = json.loads(resolved.read_text(encoding="utf-8"))
        if not isinstance(payload, dict) or not isinstance(payload.get("plugins"), list):
            raise PluginError("Marketplace requires a plugins array")
        name = str(payload.get("name") or resolved.parent.name).strip()[:120]
        entries = [
            self._normalize_entry(item, resolved.parent)
            for item in payload["plugins"][:500]
        ]
        return {"name": name, "path": str(resolved), "status": "ready", "plugins": entries}

    def entry(self, path: str | Path, plugin_name: str) -> tuple[dict[str, Any], str]:
        marketplace = self.read(path)
        matches = [item for item in marketplace["plugins"] if item["name"] == plugin_name]
        if len(matches) != 1:
            raise PluginError("Marketplace plugin entry is missing or ambiguous")
        if matches[0]["installation"] == "NOT_AVAILABLE":
            raise PermissionError("Marketplace policy marks this plugin unavailable")
        return matches[0], marketplace["name"]

    def stage(self, entry: dict[str, Any], marketplace_name: str) -> StagedPlugin:
        source = entry["source"]
        kind = source["source"]
        if kind == "local":
            root = Path(source["path"]).resolve()
            return StagedPlugin(
                root=root,
                receipt={
                    "source_type": "local_marketplace",
                    "source_locator": str(root),
                    "resolved_revision": "local",
                    "integrity": "",
                    "marketplace": marketplace_name,
                },
            )
        if kind in {"url", "git-subdir"}:
            return self._stage_git(source, marketplace_name)
        if kind == "npm":
            return self._stage_npm(source, marketplace_name)
        raise PluginError("Unsupported marketplace source")

    def _stage_git(self, source: dict[str, str], marketplace: str) -> StagedPlugin:
        url = source["url"]
        selector = source.get("sha") or source.get("ref") or "HEAD"
        temporary = Path(tempfile.mkdtemp(prefix="bigbox-plugin-git-")).resolve()
        repository = temporary / "repository"
        try:
            self._checked(
                ["git", "clone", "--no-checkout", "--filter=blob:none", "--", url, str(repository)],
                temporary,
            )
            revision = self._checked(
                ["git", "rev-parse", "--verify", f"{selector}^{{commit}}"], repository
            ).strip().casefold()
            if not _GIT_SHA.fullmatch(revision):
                raise PluginError("Git source did not resolve to a full commit SHA")
            expected = source.get("sha")
            if expected and revision != expected.casefold():
                raise PluginError("Git source SHA does not match resolved commit")
            self._checked(
                ["git", "-c", "core.symlinks=false", "checkout", "--detach", revision, "--"],
                repository,
            )
            metadata = repository / ".git"
            if metadata.is_dir():
                shutil.rmtree(metadata)
            elif metadata.exists():
                metadata.unlink()
            plugin_root = repository
            if source["source"] == "git-subdir":
                plugin_root = self._contained(repository, source["path"])
            if not plugin_root.is_dir():
                raise PluginError("Git plugin subdirectory does not exist")
            return StagedPlugin(
                root=plugin_root,
                receipt={
                    "source_type": source["source"],
                    "source_locator": url,
                    "resolved_revision": revision,
                    "integrity": f"git:{revision}",
                    "marketplace": marketplace,
                    "_temporary_root": str(temporary),
                },
            )
        except Exception:
            shutil.rmtree(temporary, ignore_errors=True)
            raise

    def _stage_npm(self, source: dict[str, str], marketplace: str) -> StagedPlugin:
        temporary = Path(tempfile.mkdtemp(prefix="bigbox-plugin-npm-")).resolve()
        try:
            specifier = f"{source['package']}@{source.get('version') or 'latest'}"
            registry_args = ["--registry", source["registry"]] if source.get("registry") else []
            metadata_text = self._checked(
                ["npm", "view", specifier, "version", "dist.integrity", "--json", *registry_args],
                temporary,
            )
            metadata = json.loads(metadata_text)
            version = str(metadata.get("version") or "")
            integrity = str(
                (metadata.get("dist") or {}).get("integrity")
                or metadata.get("dist.integrity")
                or ""
            )
            if not version or not integrity.startswith("sha512-"):
                raise PluginError("NPM registry did not provide exact version and SHA-512 integrity")
            exact = f"{source['package']}@{version}"
            packed = json.loads(
                self._checked(
                    [
                        "npm", "pack", exact, "--ignore-scripts", "--json",
                        "--pack-destination", str(temporary), *registry_args,
                    ],
                    temporary,
                )
            )
            if not isinstance(packed, list) or len(packed) != 1:
                raise PluginError("NPM pack did not return one archive")
            archive = (temporary / str(packed[0].get("filename") or "")).resolve()
            if temporary not in archive.parents or not archive.is_file():
                raise PluginError("NPM pack returned an invalid archive path")
            self._verify_integrity(archive, integrity)
            extracted = temporary / "extracted"
            self._extract_package_archive(archive, extracted)
            return StagedPlugin(
                root=extracted,
                receipt={
                    "source_type": "npm",
                    "source_locator": source["package"],
                    "resolved_revision": version,
                    "integrity": integrity,
                    "marketplace": marketplace,
                    "_temporary_root": str(temporary),
                },
            )
        except Exception:
            shutil.rmtree(temporary, ignore_errors=True)
            raise

    def cleanup(self, staged: StagedPlugin) -> None:
        temporary = staged.receipt.get("_temporary_root")
        if temporary:
            shutil.rmtree(Path(temporary), ignore_errors=True)

    def _normalize_entry(self, value: Any, root: Path) -> dict[str, Any]:
        if not isinstance(value, dict):
            raise PluginError("Marketplace plugin entry must be an object")
        name = str(value.get("name") or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9._-]{1,120}", name):
            raise PluginError("Marketplace plugin name is invalid")
        raw_source = value.get("source")
        if isinstance(raw_source, str):
            raw_source = {"source": "local", "path": raw_source}
        if not isinstance(raw_source, dict):
            raise PluginError("Marketplace plugin source must be an object")
        source = self._normalize_source(raw_source, root)
        policy = value.get("policy") if isinstance(value.get("policy"), dict) else {}
        installation = str(policy.get("installation") or "AVAILABLE")
        if installation not in {"AVAILABLE", "INSTALLED_BY_DEFAULT", "NOT_AVAILABLE"}:
            raise PluginError("Marketplace installation policy is invalid")
        return {
            "name": name,
            "source": source,
            "installation": installation,
            "authentication": str(policy.get("authentication") or "ON_INSTALL")[:50],
            "category": str(value.get("category") or "")[:100],
        }

    def _normalize_source(self, value: dict[str, Any], root: Path) -> dict[str, str]:
        kind = str(value.get("source") or "").strip()
        if kind == "local":
            raw = str(value.get("path") or "")
            if not raw.startswith("./"):
                raise PluginError("Local marketplace paths must start with ./")
            path = self._contained(root, raw)
            if not self._authorized_source(path):
                raise PermissionError("Local marketplace plugin is outside authorized roots")
            return {"source": "local", "path": str(path)}
        if kind in {"url", "git-subdir"}:
            url = self._git_url(str(value.get("url") or ""))
            result = {"source": kind, "url": url}
            sha = str(value.get("sha") or "").casefold()
            ref = str(value.get("ref") or "")
            if sha:
                if not _GIT_SHA.fullmatch(sha):
                    raise PluginError("Git marketplace SHA must be 40 hexadecimal characters")
                result["sha"] = sha
            elif ref:
                if len(ref) > 300 or ref.startswith("-") or "\x00" in ref:
                    raise PluginError("Git marketplace ref is invalid")
                result["ref"] = ref
            if urlparse(url).scheme == "http" and "sha" not in result:
                raise PluginError("HTTP Git sources require an immutable full SHA")
            if kind == "git-subdir":
                path = str(value.get("path") or "")
                if not path.startswith("./") or ".." in PurePosixPath(path).parts:
                    raise PluginError("Git plugin subdirectory is invalid")
                result["path"] = path
            return result
        if kind == "npm":
            package = str(value.get("package") or "").casefold()
            if not _NPM_PACKAGE.fullmatch(package):
                raise PluginError("NPM package name is invalid")
            version = str(value.get("version") or "latest")
            if len(version) > 200 or any(char in version for char in ("/", "\\", ":")):
                raise PluginError("NPM version selector cannot be a path or URL")
            result = {"source": "npm", "package": package, "version": version}
            registry = str(value.get("registry") or "")
            if registry:
                parsed = urlparse(registry)
                if (
                    parsed.scheme != "https" or not parsed.hostname
                    or parsed.username or parsed.password or parsed.query or parsed.fragment
                ):
                    raise PluginError("NPM registry must be a credential-free HTTPS URL")
                result["registry"] = registry.rstrip("/")
            return result
        raise PluginError("Marketplace source type is unsupported")

    @staticmethod
    def _git_url(value: str) -> str:
        if value.startswith("-") or "\x00" in value or len(value) > 2_000:
            raise PluginError("Git URL is invalid")
        parsed = urlparse(value)
        https = parsed.scheme in {"https", "http"} and parsed.hostname
        ssh = bool(re.fullmatch(r"(?:ssh://)?[A-Za-z0-9._-]+@[A-Za-z0-9._-]+(?::|/).+", value))
        if not (https or ssh) or parsed.username and parsed.scheme != "ssh" or parsed.password:
            raise PluginError("Git URL must be credential-free HTTP(S) or SSH")
        return value

    def _authorized_marketplace(self, path: Path) -> bool:
        personal = (Path.home() / ".agents" / "plugins").resolve()
        return self._inside(path, personal) or self._authorized_source(path)

    def _authorized_source(self, path: Path) -> bool:
        return any(self._inside(path, root) for root in self.allowed_roots)

    @staticmethod
    def _inside(path: Path, root: Path) -> bool:
        return path == root or root in path.parents

    @staticmethod
    def _contained(root: Path, relative: str) -> Path:
        candidate = (root / relative).resolve()
        if candidate != root and root not in candidate.parents:
            raise PluginError("Marketplace path escapes its root")
        return candidate

    def _checked(self, argv: list[str], cwd: Path | None) -> str:
        completed = self._command_runner(argv, cwd)
        output = (completed.stdout or "")[:MAX_COMMAND_OUTPUT]
        if completed.returncode != 0:
            raise PluginError(f"Marketplace command failed: {Path(argv[0]).name}")
        return output

    @staticmethod
    def _run(argv: list[str], cwd: Path | None) -> subprocess.CompletedProcess[str]:
        environment = {
            key: value for key, value in os.environ.items()
            if key.casefold() in {"path", "pathext", "systemroot", "windir", "home", "userprofile", "appdata", "localappdata", "npm_config_userconfig"}
        }
        environment.update({"GIT_TERMINAL_PROMPT": "0", "NPM_CONFIG_IGNORE_SCRIPTS": "true"})
        return subprocess.run(
            argv, cwd=cwd, env=environment, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=120, check=False,
            shell=False,
        )

    @staticmethod
    def _verify_integrity(path: Path, integrity: str) -> None:
        if path.stat().st_size > MAX_PLUGIN_BYTES:
            raise PluginError("NPM archive exceeds plugin size limits")
        expected = integrity.removeprefix("sha512-")
        actual = base64.b64encode(hashlib.sha512(path.read_bytes()).digest()).decode()
        if actual != expected:
            raise PluginError("NPM archive integrity verification failed")

    @staticmethod
    def _extract_package_archive(archive: Path, destination: Path) -> None:
        destination = destination.resolve()
        destination.mkdir(parents=True)
        entries = total = 0
        with tarfile.open(archive, "r:gz") as stream:
            for member in stream:
                entries += 1
                if entries > MAX_PLUGIN_ENTRIES:
                    raise PluginError("NPM archive exceeds entry limits")
                path = PurePosixPath(member.name)
                if (
                    not path.parts
                    or path.parts[0] != "package"
                    or ".." in path.parts
                    or len(member.name) > 1_000
                ):
                    raise PluginError("NPM archive contains an unsafe path")
                if member.issym() or member.islnk() or member.isdev():
                    raise PluginError("NPM archive links and devices are not trusted")
                relative = PurePosixPath(*path.parts[1:])
                if not relative.parts:
                    continue
                target = (destination / Path(*relative.parts)).resolve()
                if destination.resolve() not in target.parents:
                    raise PluginError("NPM archive path escapes extraction root")
                if member.isdir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                if not member.isfile() or member.size > MAX_ARCHIVE_MEMBER_BYTES:
                    raise PluginError("NPM archive member is unsupported or too large")
                total += member.size
                if total > MAX_PLUGIN_BYTES:
                    raise PluginError("NPM archive exceeds plugin size limits")
                target.parent.mkdir(parents=True, exist_ok=True)
                source = stream.extractfile(member)
                if source is None:
                    raise PluginError("NPM archive member cannot be read")
                with source, target.open("xb") as output:
                    shutil.copyfileobj(source, output)

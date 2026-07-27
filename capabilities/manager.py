"""Persistent Skills and MCP capability management."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from uuid import uuid4


def default_capability_path() -> Path:
    """Return a stable per-user configuration path independent of installation."""
    app_data = os.environ.get("APPDATA")
    base = Path(app_data) if app_data else Path.home() / ".config"
    return base / "Bigbox-AI-Agent" / "config" / "capabilities.json"


class CapabilityManager:
    """Discover Skills and manage Bigbox MCP server definitions."""

    def __init__(
        self,
        path: str | Path | None = None,
        *,
        skill_roots: list[str | Path] | None = None,
        runtime_workspace: str | Path | None = None,
    ) -> None:
        self.path = Path(path or default_capability_path()).resolve()
        self.runtime_workspace = Path(runtime_workspace or Path.cwd()).resolve()
        self.skill_roots = [
            Path(item).expanduser().resolve()
            for item in (
                skill_roots
                or [
                    Path.home() / ".codex" / "skills",
                    Path.home() / ".agents" / "skills",
                ]
            )
        ]

    def snapshot(self) -> dict[str, Any]:
        state = self._load()
        skills = self.discover_skills(state.get("skills", {}))
        servers = [self._public_server(item) for item in state.get("mcp_servers", [])]
        return {
            "config_path": str(self.path.parent),
            "runtime_workspace": str(self.runtime_workspace),
            "skills": skills,
            "mcp_servers": servers,
            "permissions": self._permission_policy(state),
            "summary": {
                "skills_total": len(skills),
                "skills_enabled": sum(item["enabled"] for item in skills),
                "mcp_total": len(servers),
                "mcp_enabled": sum(item["enabled"] for item in servers),
            },
        }

    def update_permissions(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Persist validated local file and command authorization."""
        roots = []
        for item in payload.get("roots", []):
            path = Path(str(item)).expanduser().resolve()
            if not path.is_dir():
                raise ValueError(f"Authorized directory does not exist: {path}")
            if str(path) not in roots:
                roots.append(str(path))
        mode = str(payload.get("command_mode", "controlled"))
        if mode not in {"off", "controlled", "full"}:
            raise ValueError("Invalid command permission mode")
        state = self._load()
        state["permissions"] = {
            "roots": roots,
            "command_mode": mode,
            "manager_access": bool(payload.get("manager_access", True)),
        }
        self._save(state)
        return self._permission_policy(state)

    def discover_skills(
        self,
        overrides: dict[str, bool] | None = None,
    ) -> list[dict[str, Any]]:
        """Scan known roots and return normalized Skill metadata."""
        overrides = overrides or {}
        discovered: list[dict[str, Any]] = []
        for root in self.skill_roots:
            if not root.is_dir():
                continue
            for entrypoint in sorted(root.rglob("SKILL.md")):
                metadata = self._read_skill(entrypoint)
                identity = hashlib.sha1(
                    str(entrypoint.resolve()).casefold().encode("utf-8")
                ).hexdigest()[:16]
                discovered.append(
                    {
                        "id": identity,
                        "name": metadata.get("name") or entrypoint.parent.name,
                        "description": metadata.get("description") or "",
                        "version": metadata.get("version") or "",
                        "source": root.name,
                        "path": str(entrypoint.parent),
                        "enabled": overrides.get(identity, True),
                    }
                )
        return discovered

    def set_skill_enabled(self, skill_id: str, enabled: bool) -> dict[str, Any]:
        state = self._load()
        known = {item["id"]: item for item in self.discover_skills()}
        if skill_id not in known:
            raise KeyError("Skill not found")
        state.setdefault("skills", {})[skill_id] = enabled
        self._save(state)
        return {**known[skill_id], "enabled": enabled}

    def add_mcp_server(self, payload: dict[str, Any]) -> dict[str, Any]:
        state = self._load()
        server = self._normalize_server(payload)
        server["id"] = uuid4().hex
        state.setdefault("mcp_servers", []).append(server)
        self._save(state)
        return self._public_server(server)

    def update_mcp_server(
        self,
        server_id: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        state = self._load()
        index = self._server_index(state, server_id)
        current = state["mcp_servers"][index]
        merged = {**current, **payload, "id": server_id}
        if payload.get("environment") is None:
            merged["environment"] = current.get("environment", {})
        server = self._normalize_server(merged)
        server["id"] = server_id
        state["mcp_servers"][index] = server
        self._save(state)
        return self._public_server(server)

    def delete_mcp_server(self, server_id: str) -> None:
        state = self._load()
        index = self._server_index(state, server_id)
        state["mcp_servers"].pop(index)
        self._save(state)

    def test_mcp_server(self, server_id: str) -> dict[str, Any]:
        state = self._load()
        server = state["mcp_servers"][self._server_index(state, server_id)]
        started = time.monotonic()
        transport = server["transport"]
        if transport == "stdio":
            command = server.get("command", "")
            executable = shutil.which(command) or (
                command if command and Path(command).is_file() else None
            )
            ok = bool(executable)
            message = "命令可用，可启动 stdio 法阵" if ok else "找不到 stdio 命令"
        else:
            try:
                request = urllib.request.Request(
                    server.get("url", ""),
                    headers={"Accept": "text/event-stream, application/json"},
                    method="GET",
                )
                with urllib.request.urlopen(request, timeout=5) as response:
                    ok = response.status < 500
                    message = f"HTTP {response.status}"
            except urllib.error.HTTPError as exc:
                ok = exc.code < 500
                message = f"HTTP {exc.code}"
            except (OSError, ValueError) as exc:
                ok = False
                message = f"{type(exc).__name__}: {exc}"
        return {
            "id": server_id,
            "ok": ok,
            "status": "灵脉畅通" if ok else "法阵阻塞",
            "message": message,
            "latency_ms": int((time.monotonic() - started) * 1000),
        }

    def _load(self) -> dict[str, Any]:
        if not self.path.is_file():
            return {"skills": {}, "mcp_servers": []}
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {"skills": {}, "mcp_servers": []}
        state = {
            "skills": dict(payload.get("skills", {})),
            "mcp_servers": list(payload.get("mcp_servers", [])),
        }
        if "permissions" in payload:
            state["permissions"] = dict(payload.get("permissions") or {})
        return state

    def _save(self, state: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        backup = self.path.with_suffix(".json.bak")
        if self.path.is_file():
            shutil.copy2(self.path, backup)
        temporary = self.path.with_suffix(".json.tmp")
        temporary.write_text(
            json.dumps(state, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        os.replace(temporary, self.path)

    def _default_roots(self) -> list[str]:
        return [str(self.runtime_workspace.resolve())]

    def _permission_policy(self, state: dict[str, Any]) -> dict[str, Any]:
        is_configured = "permissions" in state
        configured = state.get("permissions") or {}
        return {
            "roots": (
                list(configured.get("roots") or [])
                if is_configured
                else self._default_roots()
            ),
            "command_mode": configured.get("command_mode", "controlled"),
            "manager_access": bool(configured.get("manager_access", True)),
            "roots_source": "configured" if is_configured else "default",
        }

    @staticmethod
    def _read_skill(entrypoint: Path) -> dict[str, str]:
        try:
            lines = entrypoint.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return {}
        if not lines or lines[0].strip() != "---":
            return {}
        result: dict[str, str] = {}
        for line in lines[1:]:
            if line.strip() == "---":
                break
            if ":" not in line:
                continue
            key, value = line.split(":", 1)
            if key.strip() in {"name", "description", "version"}:
                result[key.strip()] = value.strip().strip("\"'")
        return result

    @staticmethod
    def _normalize_server(payload: dict[str, Any]) -> dict[str, Any]:
        transport = str(payload.get("transport", "stdio")).casefold()
        if transport not in {"stdio", "http", "sse"}:
            raise ValueError("Unsupported MCP transport")
        name = str(payload.get("name", "")).strip()
        if not name:
            raise ValueError("MCP name is required")
        command = str(payload.get("command") or "").strip()
        url = str(payload.get("url") or "").strip()
        if transport == "stdio" and not command:
            raise ValueError("stdio MCP requires a command")
        if transport != "stdio" and not url.startswith(("http://", "https://")):
            raise ValueError("HTTP/SSE MCP requires an http(s) URL")
        return {
            "name": name[:120],
            "transport": transport,
            "command": command,
            "args": [str(item) for item in payload.get("args", [])][:30],
            "url": url,
            "environment": {
                str(key): str(value)
                for key, value in dict(payload.get("environment") or {}).items()
                if key
            },
            "enabled": bool(payload.get("enabled", True)),
        }

    @staticmethod
    def _public_server(server: dict[str, Any]) -> dict[str, Any]:
        return {
            key: server.get(key)
            for key in ("id", "name", "transport", "command", "args", "url", "enabled")
        } | {
            "environment_keys": sorted((server.get("environment") or {}).keys()),
        }

    @staticmethod
    def _server_index(state: dict[str, Any], server_id: str) -> int:
        for index, server in enumerate(state.get("mcp_servers", [])):
            if server.get("id") == server_id:
                return index
        raise KeyError("MCP server not found")

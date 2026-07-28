"""Persistent Skills and MCP capability management."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse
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
                    Path.home() / ".cursor" / "skills",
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

    def configured_mcp_servers(self) -> list[dict[str, Any]]:
        """Return private server definitions for the runtime, including env."""
        servers = []
        for item in self._load().get("mcp_servers", []):
            servers.append(
                {
                    **item,
                    "args": list(item.get("args") or []),
                    "environment": dict(item.get("environment") or {}),
                    "read_only_tools": list(
                        item.get("read_only_tools") or []
                    ),
                }
            )
        return servers

    def enabled_skills(self) -> list[dict[str, Any]]:
        """Return globally enabled Skills discovered for the current user."""
        return [
            skill
            for skill in self.snapshot()["skills"]
            if skill["enabled"]
        ]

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
        from tools.mcp_bridge import MCPBridge

        bridge = MCPBridge(
            [server],
            connect_timeout_seconds=5,
            call_timeout_seconds=5,
        )
        ok = False
        message = "MCP 连接失败：Unavailable"
        try:
            tools = bridge.start()
            diagnostics = bridge.diagnostics()["servers"][0]
            ok = diagnostics["status"] == "ready"
            message = (
                f"MCP initialize 成功，发现 {len(tools)} 个工具"
                if ok
                else f"MCP 连接失败：{diagnostics.get('error_type', 'Unavailable')}"
            )
        except Exception as exc:  # noqa: BLE001 - report only safe type
            message = f"MCP 连接失败：{type(exc).__name__}"
        finally:
            bridge.close()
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
        if transport != "stdio" and not url.casefold().startswith(
            ("http://", "https://")
        ):
            raise ValueError("HTTP/SSE MCP requires an http(s) URL")
        try:
            parsed_url = urlparse(url) if url else None
            url_has_credentials = bool(
                parsed_url
                and (parsed_url.username or parsed_url.password)
            )
            if parsed_url:
                _ = parsed_url.hostname
        except ValueError as exc:
            raise ValueError("MCP URL is invalid") from exc
        if url_has_credentials:
            raise ValueError("MCP URL must not contain credentials")
        environment = dict(payload.get("environment") or {})
        invalid_environment_keys = [
            str(key)
            for key in environment
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", str(key))
        ]
        if invalid_environment_keys:
            raise ValueError("MCP environment contains an invalid key")
        if len(environment) > 100:
            raise ValueError("MCP environment cannot exceed 100 entries")
        if any(len(str(value)) > 16_000 for value in environment.values()):
            raise ValueError("MCP environment value is too long")
        return {
            "name": name[:120],
            "transport": transport,
            "command": command,
            "args": [
                str(item)[:2_000]
                for item in payload.get("args", [])
            ][:30],
            "url": url,
            "environment": {
                str(key): str(value)
                for key, value in environment.items()
            },
            "read_only_tools": [
                str(item).strip()
                for item in payload.get("read_only_tools", [])
                if str(item).strip()
            ][:100],
            "enabled": bool(payload.get("enabled", True)),
        }

    @staticmethod
    def _public_server(server: dict[str, Any]) -> dict[str, Any]:
        return {
            key: server.get(key)
            for key in (
                "id",
                "name",
                "transport",
                "command",
                "args",
                "url",
                "read_only_tools",
                "enabled",
            )
        } | {
            "environment_keys": sorted((server.get("environment") or {}).keys()),
            "external": (
                CapabilityManager._is_external_url(
                    str(server.get("url") or "")
                )
                if server.get("transport") != "stdio"
                else False
            ),
        }

    @staticmethod
    def _is_external_url(url: str) -> bool:
        try:
            hostname = urlparse(url).hostname or ""
        except ValueError:
            return False
        return hostname.casefold() not in {
            "",
            "localhost",
            "127.0.0.1",
            "::1",
        }

    @staticmethod
    def _server_index(state: dict[str, Any], server_id: str) -> int:
        for index, server in enumerate(state.get("mcp_servers", [])):
            if server.get("id") == server_id:
                return index
        raise KeyError("MCP server not found")

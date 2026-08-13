"""Persistent Skills and MCP capability management."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse
from uuid import uuid4

from capabilities.admin_permissions import (
    load_admin_permission_policy,
    merge_admin_permission_policy,
)
from capabilities.hooks import HookManager
from capabilities.marketplaces import MarketplaceManager
from capabilities.org_approvals import OrgApprovalService
from capabilities.org_audit import OrgAuditService
from capabilities.org_plugin_policy import resolve_org_plugin_policy
from capabilities.org_policy import OrgPolicyStore, merge_org_permission_policies
from capabilities.permission_rules import (
    normalize_command_prefixes,
    normalize_path_patterns,
)
from capabilities.permission_templates import PermissionTemplateStore
from capabilities.plugins import PluginManager
from core.project_identities import ProjectIdentityStore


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
        plugin_roots: list[str | Path] | None = None,
        managed_plugin_root: str | Path | None = None,
        admin_policy_path: str | Path | None = None,
        org_policy_db: str | Path | None = None,
        org_host_id: str | None = None,
        user_hook_config_root: str | Path | None = None,
        managed_hook_config_paths: list[str | Path] | None = None,
        org_audit_transport: Any = None,
    ) -> None:
        self.path = Path(path or default_capability_path()).resolve()
        self.permission_events_path = self.path.parent / "permission_events.jsonl"
        self.permission_templates = PermissionTemplateStore(
            self.path.parent / "permission_templates.sqlite"
        )
        self.runtime_workspace = Path(runtime_workspace or Path.cwd()).resolve()
        self.admin_policy_path = admin_policy_path
        self.org_host_id = org_host_id
        org_database = Path(org_policy_db) if org_policy_db else self.path.parent / "org_policy.sqlite"
        self.org_policy_store = OrgPolicyStore(org_database)
        self.org_approvals = OrgApprovalService(org_database, self.org_policy_store)
        self.skill_roots = [
            Path(item).expanduser().resolve()
            for item in (
                skill_roots
                if skill_roots is not None
                else [
                    Path.home() / ".codex" / "skills",
                    Path.home() / ".agents" / "skills",
                    Path.home() / ".cursor" / "skills",
                ]
            )
        ]
        self.plugin_manager = PluginManager(
            self.path.parent / "plugins.sqlite",
            discovery_roots=(
                plugin_roots
                if plugin_roots is not None
                else [Path.home() / ".codex" / "plugins" / "cache"]
            ),
            managed_root=(managed_plugin_root or Path.home() / ".bigbox" / "plugins"),
            allowed_source_roots=[self.runtime_workspace],
        )
        self.marketplace_manager = MarketplaceManager(
            runtime_workspace=self.runtime_workspace,
            allowed_roots=[self.runtime_workspace],
        )
        self.hook_manager = HookManager(
            self.path.parent / "hooks.sqlite",
            plugin_manager=self.plugin_manager,
            data_root=self.path.parent / "plugin_data",
            user_config_root=user_hook_config_root,
            managed_config_paths=managed_hook_config_paths,
        )
        # Organization plugin/Hook policy (task 09): the provider only tightens.
        self.plugin_manager.set_org_policy_provider(self._org_plugin_policy)
        self.hook_manager.set_org_policy_provider(self._org_plugin_policy)
        self.org_audit = OrgAuditService(
            self.path.parent / "org_audit.sqlite",
            plugin_database=self.plugin_manager.database,
            hook_database=self.hook_manager.database,
            policy_store=self.org_policy_store,
            host_id=self.org_host_id,
            project_key_resolver=lambda: self._active_project_key(
                self.runtime_workspace
            ),
            transport=org_audit_transport,
        )

    def _org_plugin_policy(self) -> dict[str, Any]:
        """Effective organization plugin/Hook policy for this host/project."""
        return resolve_org_plugin_policy(
            self.org_policy_store,
            host_id=self.org_host_id,
            project_key=self._active_project_key(self.runtime_workspace),
        )

    def org_capability_view(self) -> dict[str, Any]:
        """Read-only org lock view: sources, signatures, effective capabilities."""
        policy = self._org_plugin_policy()
        effective_capabilities = {
            "command_hooks": not policy["disable_command_hooks"],
            "hook_debugger": not policy["disable_hook_debugger"],
            "hook_timeout_max_seconds": policy["hook_timeout_max_seconds"],
            "hook_background_concurrency_max": (
                policy["hook_background_concurrency_max"]
            ),
            "allowed_component_types": (
                sorted(policy["allowed_component_types"])
                if policy["allowed_component_types"] is not None
                else None
            ),
            "required_plugins": sorted(policy["required_plugins"]),
        }
        plugins = self.plugin_manager.discover()
        installed_names = {plugin["name"].casefold() for plugin in plugins}
        return {
            "status": policy["status"],
            "enforced": policy["enforced"],
            "new_trust_blocked": policy["new_trust_blocked"],
            "audit_expired": policy["audit_expired"],
            "orgs": policy["orgs"],
            "effective_capabilities": effective_capabilities,
            "plugin_locks": [
                {
                    "plugin_id": plugin["id"],
                    "name": plugin["name"],
                    "org_status": plugin.get("org_status"),
                    "org_reason": plugin.get("org_reason"),
                }
                for plugin in plugins
                if plugin.get("org_status") is not None
            ],
            "required_missing": sorted(
                policy["required_plugins"] - installed_names
            ),
            "audit": self.org_audit.status(),
            "editable": False,
        }

    def snapshot(self, *, project_root: str | Path | None = None) -> dict[str, Any]:
        active_project = Path(project_root or self.runtime_workspace).resolve()
        state = self._load()
        org_policy = self._org_plugin_policy()
        plugins = self.plugin_manager.discover()
        public_plugins = [
            {key: value for key, value in plugin.items() if not key.startswith("_")}
            for plugin in plugins
        ]
        hooks = self.hook_manager.discover(project_root=active_project)
        plugin_skill_roots = [
            item["skills_path"]
            for item in plugins
            if item["effective_enabled"] and item.get("skills_path")
        ]
        skills = self.discover_skills(
            state.get("skills", {}),
            additional_roots=plugin_skill_roots,
        )
        private_servers = [
            *state.get("mcp_servers", []),
            *self._plugin_mcp_servers(plugins),
        ]
        servers = [self._public_server(item) for item in private_servers]
        plugin_mcp_by_name = {
            (server.get("source_plugin_id"), server.get("name")): server
            for server in private_servers
            if server.get("source_plugin_id")
        }
        apps = [
            {
                **app,
                "plugin_id": plugin["id"],
                "plugin_name": plugin["name"],
                "mcp_server_id": plugin_mcp_by_name.get(
                    (plugin["id"], app["name"]), {}
                ).get("id"),
                "runtime_status": (
                    "ready"
                    if (plugin["id"], app["name"]) in plugin_mcp_by_name
                    else "external_registration_required"
                ),
            }
            for plugin in plugins
            if plugin["effective_enabled"]
            for app in plugin.get("apps", [])
        ]
        return {
            "config_path": str(self.path.parent),
            "runtime_workspace": str(self.runtime_workspace),
            "skills": skills,
            "mcp_servers": servers,
            "apps": apps,
            "plugins": public_plugins,
            "hooks": hooks,
            "hook_project_layer": self.hook_manager.project_layer(active_project),
            "hook_events": self.hook_manager.events(),
            "plugin_publishers": self.plugin_manager.publishers(),
            "marketplaces": self.marketplace_manager.discover(),
            "plugin_events": self.plugin_manager.events()[-100:],
            "permissions": self.effective_permission_policy(
                state,
                project_key=self._active_project_key(active_project),
            ),
            "org_capabilities": {
                "status": org_policy["status"],
                "enforced": org_policy["enforced"],
                "new_trust_blocked": org_policy["new_trust_blocked"],
                "disable_command_hooks": org_policy["disable_command_hooks"],
                "disable_hook_debugger": org_policy["disable_hook_debugger"],
                "orgs": org_policy["orgs"],
                "audit": OrgAuditService.mobile_projection(self.org_audit.status()),
            },
            "permission_events": self.permission_events(50),
            "summary": {
                "skills_total": len(skills),
                "skills_enabled": sum(item["enabled"] for item in skills),
                "mcp_total": len(servers),
                "mcp_enabled": sum(item["enabled"] for item in servers),
                "apps_total": len(apps),
                "plugins_total": len(plugins),
                "plugins_enabled": sum(item["effective_enabled"] for item in plugins),
                "hooks_total": len(hooks),
                "hooks_enabled": sum(item.get("effective_enabled", False) for item in hooks),
                "hooks_review": sum(
                    item.get("trust_status") in {"review", "modified"} for item in hooks
                ),
            },
        }

    def _active_project_key(self, active_project: Path) -> str | None:
        """Resolve the portable project key only when org selectors require it."""
        if not self.org_policy_store.needs_project_key():
            return None
        try:
            return ProjectIdentityStore.portable_key(active_project)
        except OSError:
            return None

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
        servers.extend(self._plugin_mcp_servers(self.plugin_manager.discover()))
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
        manager_access = bool(payload.get("manager_access", True))
        execution_owner = str(
            payload.get("execution_owner")
            or ("manager" if manager_access else "work")
        )
        if execution_owner not in {"manager", "work"}:
            raise ValueError("Invalid execution owner")
        if execution_owner == "manager" and not manager_access:
            raise ValueError("Manager execution requires direct tool access")
        denied_paths = self._normalize_path_patterns(payload.get("denied_paths", []))
        read_only_paths = self._normalize_path_patterns(
            payload.get("read_only_paths", [])
        )
        allowed_commands = self._normalize_command_prefixes(
            payload.get("allowed_commands", [])
        )
        denied_commands = self._normalize_command_prefixes(
            payload.get("denied_commands", [])
        )
        state = self._load()
        before = self.effective_permission_policy(state)
        state["permissions"] = {
            "roots": roots,
            "command_mode": mode,
            "manager_access": manager_access,
            "execution_owner": execution_owner,
            "denied_paths": denied_paths,
            "read_only_paths": read_only_paths,
            "allowed_commands": allowed_commands,
            "denied_commands": denied_commands,
        }
        self._save(state)
        after = self.effective_permission_policy(state)
        self._append_permission_event(before, after)
        self.plugin_manager.allowed_source_roots = [
            self.runtime_workspace,
            *[Path(item).resolve() for item in roots],
        ]
        return after

    def permission_events(self, limit: int = 50) -> list[dict[str, Any]]:
        """Return recent value-free permission policy changes."""
        if not self.permission_events_path.is_file():
            return []
        events = []
        for line in self.permission_events_path.read_text(
            encoding="utf-8", errors="replace"
        ).splitlines():
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(event, dict):
                events.append(event)
        return events[-max(1, min(int(limit), 200)) :][::-1]

    def discover_skills(
        self,
        overrides: dict[str, bool] | None = None,
        *,
        additional_roots: list[str | Path] | None = None,
    ) -> list[dict[str, Any]]:
        """Scan known roots and return normalized Skill metadata."""
        overrides = overrides or {}
        discovered: list[dict[str, Any]] = []
        for root in [
            *self.skill_roots,
            *[Path(item).expanduser().resolve() for item in (additional_roots or [])],
        ]:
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
        known = {item["id"]: item for item in self.snapshot()["skills"]}
        if skill_id not in known:
            raise KeyError("Skill not found")
        state.setdefault("skills", {})[skill_id] = enabled
        self._save(state)
        return {**known[skill_id], "enabled": enabled}

    def install_plugin(self, source: str) -> dict[str, Any]:
        policy = self.snapshot()["permissions"]
        self.plugin_manager.allowed_source_roots = [
            self.runtime_workspace,
            *[Path(item).resolve() for item in policy["roots"]],
        ]
        result = self.plugin_manager.install(source)
        self.hook_manager.invalidate()
        return result

    def install_marketplace_plugin(
        self, marketplace_path: str, plugin_name: str
    ) -> dict[str, Any]:
        policy = self.snapshot()["permissions"]
        roots = [self.runtime_workspace, *[Path(item).resolve() for item in policy["roots"]]]
        self.marketplace_manager.allowed_roots = roots
        entry, marketplace_name = self.marketplace_manager.entry(
            marketplace_path, plugin_name
        )
        staged = self.marketplace_manager.stage(entry, marketplace_name)
        try:
            if entry["source"]["source"] == "local":
                self.plugin_manager.allowed_source_roots = roots
                result = self.plugin_manager.install(staged.root)
                self.hook_manager.invalidate()
                return result
            receipt = {
                key: value
                for key, value in staged.receipt.items()
                if not key.startswith("_")
            }
            result = self.plugin_manager.install_staged(staged.root, receipt)
            self.hook_manager.invalidate()
            return result
        finally:
            self.marketplace_manager.cleanup(staged)

    def set_plugin_trusted(
        self, plugin_id: str, trusted: bool, *, method: str = "manual"
    ) -> dict[str, Any]:
        result = self.plugin_manager.set_trusted(plugin_id, trusted, method=method)
        self.hook_manager.invalidate()
        return result

    def set_plugin_enabled(self, plugin_id: str, enabled: bool) -> dict[str, Any]:
        result = self.plugin_manager.set_enabled(plugin_id, enabled)
        self.hook_manager.invalidate()
        return result

    def set_hook_state(
        self,
        hook_id: str,
        *,
        trusted: bool | None = None,
        enabled: bool | None = None,
        project_root: str | Path | None = None,
    ) -> dict[str, Any]:
        return self.hook_manager.set_state(
            hook_id,
            trusted=trusted,
            enabled=enabled,
            project_root=project_root or self.runtime_workspace,
        )

    def set_project_hook_layer_trusted(
        self, project_root: str | Path, trusted: bool
    ) -> dict[str, Any]:
        return self.hook_manager.set_project_layer_trusted(project_root, trusted)

    def preview_hook_debug(
        self,
        hook_id: str,
        *,
        project_root: str | Path,
        matcher_value: str = "",
        sample_input: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return self.hook_manager.debug_preview(
            hook_id,
            project_root=project_root,
            matcher_value=matcher_value,
            sample_input=sample_input,
        )

    async def execute_hook_debug(
        self, preview_token: str, *, project_root: str | Path
    ) -> dict[str, Any]:
        return await self.hook_manager.debug_execute(
            preview_token, project_root=project_root
        )

    def remove_plugin(self, plugin_id: str) -> dict[str, Any]:
        result = self.plugin_manager.remove(plugin_id)
        self.hook_manager.invalidate()
        return result

    def add_plugin_publisher(self, label: str, public_key: str) -> dict[str, Any]:
        return self.plugin_manager.add_publisher(label, public_key)

    def revoke_plugin_publisher(self, key_id: str) -> dict[str, Any]:
        return self.plugin_manager.revoke_publisher(key_id)

    def _plugin_mcp_servers(
        self, plugins: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        servers: list[dict[str, Any]] = []
        for plugin in plugins:
            if not plugin["effective_enabled"]:
                continue
            for raw in plugin.get("_mcp_servers_private", []):
                payload = dict(raw)
                payload["transport"] = payload.pop(
                    "type", payload.get("transport", "stdio")
                )
                environment = payload.pop("env", payload.get("environment", {})) or {}
                resolved_environment: dict[str, str] = {}
                for key, value in dict(environment).items():
                    match = re.fullmatch(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}", str(value))
                    if match is None:
                        raise ValueError(
                            f"Plugin {plugin['name']} MCP environment values must use ${{ENV_VAR}} references"
                        )
                    variable = match.group(1)
                    if variable in os.environ:
                        resolved_environment[str(key)] = os.environ[variable]
                payload["environment"] = resolved_environment
                root = str(plugin["path"])
                payload["command"] = str(payload.get("command") or "").replace(
                    "${PLUGIN_ROOT}", root
                )
                payload["args"] = [
                    str(item).replace("${PLUGIN_ROOT}", root)
                    for item in payload.get("args", [])
                ]
                normalized = self._normalize_server(payload)
                identity = f"{plugin['id']}:{normalized['name']}"
                normalized.update(
                    {
                        "id": "plugin_" + hashlib.sha256(identity.encode()).hexdigest()[:24],
                        "source_plugin_id": plugin["id"],
                        "source_plugin_name": plugin["name"],
                        "immutable": True,
                    }
                )
                servers.append(normalized)
        return servers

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
        manager_access = bool(configured.get("manager_access", True))
        execution_owner = configured.get("execution_owner")
        if execution_owner not in {"manager", "work"}:
            execution_owner = "manager" if manager_access else "work"
        if execution_owner == "manager" and not manager_access:
            execution_owner = "work"
        rules_status = "current"
        try:
            denied_paths = self._normalize_path_patterns(
                configured.get("denied_paths", [])
            )
            read_only_paths = self._normalize_path_patterns(
                configured.get("read_only_paths", [])
            )
            allowed_commands = self._normalize_command_prefixes(
                configured.get("allowed_commands", [])
            )
            denied_commands = self._normalize_command_prefixes(
                configured.get("denied_commands", [])
            )
        except ValueError:
            denied_paths, read_only_paths = [], []
            allowed_commands, denied_commands = [], []
            rules_status = "invalid_blocked"
        return {
            "roots": (
                list(configured.get("roots") or [])
                if is_configured
                else self._default_roots()
            ),
            "command_mode": configured.get("command_mode", "controlled"),
            "manager_access": manager_access,
            "execution_owner": execution_owner,
            "denied_paths": denied_paths,
            "read_only_paths": read_only_paths,
            "allowed_commands": allowed_commands,
            "denied_commands": denied_commands,
            "rules_status": rules_status,
            "roots_source": "configured" if is_configured else "default",
        }

    def effective_permission_policy(
        self,
        state: dict[str, Any] | None = None,
        *,
        project_key: str | None = None,
    ) -> dict[str, Any]:
        """Return user permissions narrowed by deployment and organization layers."""
        user_policy = self._permission_policy(state if state is not None else self._load())
        managed = load_admin_permission_policy(self.admin_policy_path)
        effective, _summary = merge_admin_permission_policy(user_policy, managed)
        layers = self.org_policy_store.layers(
            host_id=self.org_host_id,
            project_key=project_key,
        )
        effective, _org_summary = merge_org_permission_policies(effective, layers)
        return effective

    @staticmethod
    def _normalize_path_patterns(values: Any) -> list[str]:
        return normalize_path_patterns(values)

    @staticmethod
    def _normalize_command_prefixes(values: Any) -> list[list[str]]:
        return normalize_command_prefixes(values)

    def _append_permission_event(
        self,
        before: dict[str, Any],
        after: dict[str, Any],
    ) -> None:
        def fingerprint(policy: dict[str, Any]) -> str:
            canonical = json.dumps(
                policy,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            )
            return hashlib.sha256(canonical.encode()).hexdigest()

        event = {
            "event_id": f"permission_{uuid4().hex}",
            "created_at": datetime.now(UTC).isoformat(),
            "operation": "update",
            "before_sha256": fingerprint(before),
            "after_sha256": fingerprint(after),
            "counts": {
                key: len(after[key])
                for key in (
                    "roots",
                    "denied_paths",
                    "read_only_paths",
                    "allowed_commands",
                    "denied_commands",
                )
            },
        }
        self.permission_events_path.parent.mkdir(parents=True, exist_ok=True)
        with self.permission_events_path.open("a", encoding="utf-8", newline="\n") as stream:
            stream.write(json.dumps(event, ensure_ascii=False) + "\n")
            stream.flush()
            os.fsync(stream.fileno())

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
                "source_plugin_id",
                "source_plugin_name",
                "immutable",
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

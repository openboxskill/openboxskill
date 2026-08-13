"""Uniform, secret-free health and authority view across capability kinds."""

from __future__ import annotations

from typing import Any

from config.settings import Settings


def build_capability_inventory(
    snapshot: dict[str, Any],
    *,
    runtime_capabilities: dict[str, list[str]],
    mcp_diagnostics: dict[str, Any] | None,
    settings: Settings,
) -> list[dict[str, Any]]:
    """Normalize installed and unavailable capability surfaces for one UI/API."""
    items: list[dict[str, Any]] = []
    for skill in snapshot.get("skills", []):
        enabled = bool(skill.get("enabled"))
        items.append(
            {
                "id": f"skill:{skill['id']}",
                "kind": "skill",
                "name": skill.get("name") or skill["id"],
                "enabled": enabled,
                "health": "ready" if enabled else "disabled",
                "authority": "trusted_adapter_only",
                "source": skill.get("source", "local"),
            }
        )

    for plugin in snapshot.get("plugins", []):
        enabled = bool(plugin.get("effective_enabled"))
        trust_status = str(plugin.get("trust_status") or "discovered")
        health = "ready" if enabled else "disabled" if trust_status == "trusted" else trust_status
        items.append(
            {
                "id": f"plugin:{plugin['id']}",
                "kind": "plugin",
                "name": plugin.get("name") or plugin["id"],
                "enabled": enabled,
                "health": health,
                "authority": "fingerprint_trust_then_tool_grant",
                "source": plugin.get("source", "local"),
            }
        )

    for app in snapshot.get("apps", []):
        ready = app.get("runtime_status") == "ready"
        items.append(
            {
                "id": f"app:{app['plugin_id']}:{app['name']}",
                "kind": "app",
                "name": app.get("name") or app["id"],
                "enabled": ready,
                "health": "ready" if ready else "external_registration_required",
                "authority": "registered_mcp_mapping_only",
                "source": app.get("plugin_name", "plugin"),
                "required": bool(app.get("required")),
                "mcp_server_id": app.get("mcp_server_id"),
            }
        )

    mcp_health = {
        str(server.get("id")): server
        for server in (mcp_diagnostics or {}).get("servers", [])
    }
    for server in snapshot.get("mcp_servers", []):
        enabled = bool(server.get("enabled"))
        diagnostic = mcp_health.get(str(server.get("id")), {})
        health = "disabled" if not enabled else diagnostic.get("status", "pending")
        items.append(
            {
                "id": f"mcp:{server['id']}",
                "kind": "mcp",
                "name": server.get("name") or server["id"],
                "enabled": enabled,
                "health": health,
                "authority": (
                    "declared_read_only_then_approval"
                    if server.get("read_only_tools")
                    else "approval_required"
                ),
                "source": (
                    f"plugin:{server['source_plugin_name']}"
                    if server.get("source_plugin_name")
                    else "external"
                    if server.get("external")
                    else "local"
                ),
                "tool_count": int(diagnostic.get("tools", 0)),
                "error_type": diagnostic.get("error_type"),
            }
        )

    work_tools = set(runtime_capabilities.get("work_agent", []))
    integrations = (
        ("codex", settings.enable_codex_tool, True, "delegate_to_codex"),
        (
            "factory",
            settings.enable_factory_tool,
            bool(settings.factory_api_key),
            "delegate_to_factory_droid",
        ),
        ("kimi", settings.enable_kimi_tool, True, "delegate_to_kimi_code"),
        (
            "cursor",
            settings.enable_cursor_cloud_tool,
            bool(settings.cursor_api_key),
            "delegate_to_cursor_cloud",
        ),
        ("n8n", bool(settings.n8n_webhook_url), True, "call_n8n_webhook"),
    )
    for name, enabled, configured, tool_name in integrations:
        available = tool_name in work_tools
        items.append(
            {
                "id": f"integration:{name}",
                "kind": "integration",
                "name": name,
                "enabled": bool(enabled),
                "health": (
                    "disabled"
                    if not enabled
                    else "ready"
                    if configured and available
                    else "unavailable"
                ),
                "authority": "execution_contract_and_runtime_approval",
                "source": "local_cli" if name in {"codex", "factory", "kimi"} else "external",
            }
        )

    interaction_health = (mcp_diagnostics or {}).get("interactions", {})
    for name, surface in (("browser", "browser"), ("computer_use", "computer")):
        tool_count = int(interaction_health.get(surface, 0))
        items.append(
            {
                "id": f"interaction:{name}",
                "kind": "interaction",
                "name": name,
                "enabled": tool_count > 0,
                "health": "ready" if tool_count > 0 else "unavailable",
                "authority": (
                    "observe_then_approve_actions" if tool_count > 0 else "not_registered"
                ),
                "source": "mcp" if tool_count > 0 else "none",
                "tool_count": tool_count,
            }
        )
    return sorted(items, key=lambda item: (item["kind"], item["name"]))

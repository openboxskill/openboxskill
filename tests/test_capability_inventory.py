from config.settings import Settings
from core.capability_inventory import build_capability_inventory


def test_inventory_unifies_health_and_authority_without_secrets(tmp_path):
    settings = Settings(
        _env_file=None,
        llm_provider="local",
        agent_workspace=tmp_path,
        cursor_api_key="secret-cursor",
        factory_api_key="secret-factory",
        n8n_webhook_url="https://example.test/hook",
    )
    inventory = build_capability_inventory(
        {
            "skills": [
                {"id": "s1", "name": "Demo", "enabled": True, "source": "skills"}
            ],
            "plugins": [
                {
                    "id": "p1",
                    "name": "Plugin",
                    "effective_enabled": False,
                    "trust_status": "modified",
                    "source": "codex_or_external",
                }
            ],
            "apps": [
                {
                    "name": "demo",
                    "id": "connector_demo",
                    "plugin_id": "p2",
                    "plugin_name": "Demo plugin",
                    "required": True,
                    "runtime_status": "external_registration_required",
                    "mcp_server_id": None,
                }
            ],
            "mcp_servers": [
                {
                    "id": "m1",
                    "name": "Remote",
                    "enabled": True,
                    "external": True,
                    "read_only_tools": ["search"],
                }
            ],
        },
        runtime_capabilities={
            "work_agent": [
                "delegate_to_factory_droid",
                "delegate_to_cursor_cloud",
                "call_n8n_webhook",
            ]
        },
        mcp_diagnostics={
            "servers": [{"id": "m1", "status": "ready", "tools": 3}]
        },
        settings=settings,
    )

    by_id = {item["id"]: item for item in inventory}
    assert by_id["skill:s1"]["authority"] == "trusted_adapter_only"
    assert by_id["mcp:m1"]["health"] == "ready"
    assert by_id["mcp:m1"]["tool_count"] == 3
    assert by_id["plugin:p1"]["health"] == "modified"
    assert by_id["plugin:p1"]["authority"] == "fingerprint_trust_then_tool_grant"
    assert by_id["app:p2:demo"]["authority"] == "registered_mcp_mapping_only"
    assert by_id["app:p2:demo"]["required"] is True
    assert by_id["app:p2:demo"]["health"] == "external_registration_required"
    assert by_id["integration:factory"]["health"] == "ready"
    assert by_id["interaction:browser"]["health"] == "unavailable"
    assert "secret-cursor" not in str(inventory)
    assert "secret-factory" not in str(inventory)


def test_live_mcp_interaction_routes_mark_surfaces_ready(tmp_path):
    inventory = build_capability_inventory(
        {"skills": [], "mcp_servers": []},
        runtime_capabilities={"work_agent": []},
        mcp_diagnostics={"servers": [], "interactions": {"browser": 3, "computer": 1}},
        settings=Settings(_env_file=None, llm_provider="local", agent_workspace=tmp_path),
    )
    by_id = {item["id"]: item for item in inventory}

    assert by_id["interaction:browser"]["health"] == "ready"
    assert by_id["interaction:browser"]["tool_count"] == 3
    assert by_id["interaction:computer_use"]["authority"] == (
        "observe_then_approve_actions"
    )

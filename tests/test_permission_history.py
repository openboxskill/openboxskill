from capabilities.permission_history import project_permission_event


def test_permission_history_projection_is_value_free_and_bounded():
    projected = project_permission_event(
        {
            "event_id": f"permission_{'a' * 32}",
            "run_sha256": "c" * 64,
            "occurred_at": 123.5,
            "tool": "read_workspace_file",
            "code": "path_denied",
            "scope": "task",
            "category": "path",
            "operation": "read",
            "rule_sha256": "b" * 64,
            "outcome": "blocked",
            "arguments": {"relative_path": "private/secret.txt"},
            "raw_rule": "private/**",
        }
    )

    assert projected is not None
    assert set(projected) == {
        "event_id",
        "run_sha256",
        "occurred_at",
        "tool",
        "code",
        "scope",
        "category",
        "operation",
        "rule_sha256",
        "outcome",
    }
    assert "private" not in str(projected)


def test_permission_history_projection_drops_malformed_events():
    assert project_permission_event({"event_id": "not-stable"}) is None
    assert project_permission_event({"event_id": f"permission_{'a' * 32}"}) is None

"""Reusable task-permission templates are durable copies, not live links."""

from __future__ import annotations

from capabilities.permission_templates import PermissionTemplateStore
from capabilities.task_permissions import normalize_task_permission_policy


def test_template_store_persists_and_enforces_unique_names(tmp_path):
    path = tmp_path / "templates.sqlite"
    root = tmp_path / "project"
    root.mkdir()
    policy = normalize_task_permission_policy(
        {"roots": [str(root)], "denied_paths": ["private/**"]},
        [root],
    )
    first = PermissionTemplateStore(path)
    created = first.create("只读项目", policy)

    restarted = PermissionTemplateStore(path)
    restored = restarted.get(created["template_id"])

    assert restored["name"] == "只读项目"
    assert restored["policy"] == policy
    assert restarted.list() == [restored]

import hashlib

from core.project_profiles import ProjectProfileStore


def test_project_profile_default_is_persistent_resettable_and_audited(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    before = set(project.iterdir())
    store = ProjectProfileStore(tmp_path / "profiles.sqlite")

    assert store.get(project)["effective_default_mode"] == "build"
    planned = store.set_default_mode(project, "plan")
    reopened = ProjectProfileStore(tmp_path / "profiles.sqlite")

    assert planned["configured"] is True
    assert reopened.get(project)["default_mode"] == "plan"
    reset = reopened.set_default_mode(project, None)
    assert reset["configured"] is False
    assert [item["action"] for item in reopened.events(project)] == [
        "reset_default_mode",
        "set_default_mode",
    ]
    assert set(project.iterdir()) == before


def test_project_guidance_versions_are_deduplicated_and_pruned_per_target(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    target = project / "AGENTS.md"
    store = ProjectProfileStore(tmp_path / "profiles.sqlite")

    for index in range(105):
        content = f"rule version {index}\n".encode()
        store.record_guidance_versions(
            project,
            thread_id="version-retention",
            target_path=target,
            versions=[(hashlib.sha256(content).hexdigest(), content)],
        )
    latest = store.guidance_versions(project, target, limit=100)
    duplicate = b"rule version 104\n"
    store.record_guidance_versions(
        project,
        thread_id="version-retention",
        target_path=target,
        versions=[(hashlib.sha256(duplicate).hexdigest(), duplicate)],
    )

    assert len(latest) == 100
    assert len(store.guidance_versions(project, target, limit=100)) == 100
    assert all("content" not in item for item in latest)

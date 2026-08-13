import subprocess

import pytest

from core.project_identities import ProjectIdentityStore
from core.projects import ProjectCatalog


def git_origin(url: str):
    return subprocess.CompletedProcess([], 0, f"{url}\n", "")


def test_project_identity_survives_restart_and_unambiguous_move(tmp_path, monkeypatch):
    old = tmp_path / "old-checkout"
    old.mkdir()
    (old / ".git").mkdir()
    database = tmp_path / "identities.sqlite"
    secret_url = "https://token-secret@example.com/team/repo.git"
    monkeypatch.setattr(subprocess, "run", lambda *_args, **_kwargs: git_origin(secret_url))
    store = ProjectIdentityStore(database)
    original = store.get_or_create(old)
    reopened = ProjectIdentityStore(database)

    assert reopened.get_or_create(old) == original
    moved = tmp_path / "moved-checkout"
    old.rename(moved)
    rebound = reopened.get_or_create(moved)

    assert rebound["project_id"] == original["project_id"]
    assert reopened.resolve(original["project_id"]) == moved.resolve()
    assert secret_url.encode() not in database.read_bytes()
    assert b"token-secret" not in database.read_bytes()


def test_portable_project_identity_fails_closed_when_multiple_checkouts_match(
    tmp_path, monkeypatch
):
    first = tmp_path / "first"
    second = tmp_path / "second"
    first.mkdir()
    second.mkdir()
    (first / ".git").mkdir()
    (second / ".git").mkdir()
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *_args, **_kwargs: git_origin("git@example.com:team/repo.git"),
    )
    store = ProjectIdentityStore(tmp_path / "identities.sqlite")
    first_identity = store.get_or_create(first)
    second_identity = store.get_or_create(second)
    catalog = ProjectCatalog([tmp_path], first, identity_store=store)

    assert first_identity["project_id"] != second_identity["project_id"]
    with pytest.raises(ValueError, match="ambiguous"):
        catalog.resolve_project(portable_key=first_identity["portable_key"])


def test_catalog_resolves_tree_and_context_by_opaque_project_id(tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    (project / "pyproject.toml").write_text("[project]\nname='demo'\n", encoding="utf-8")
    monkeypatch.setattr(
        subprocess, "run", lambda *_args, **_kwargs: subprocess.CompletedProcess([], 1, "", "")
    )
    store = ProjectIdentityStore(tmp_path / "identities.sqlite")
    catalog = ProjectCatalog([tmp_path], project, identity_store=store)
    item = catalog.projects()[0]

    tree = catalog.tree(None, project_id=item["project_id"])
    context = catalog.normalize_context({"project_id": item["project_id"]})

    assert tree["project"]["project_id"] == item["project_id"]
    assert context["project_id"] == item["project_id"]
    assert context["project_path"] == str(project.resolve())

    other = tmp_path / "other"
    other.mkdir()
    with pytest.raises(ValueError, match="different checkouts"):
        catalog.normalize_context(
            {"project_id": item["project_id"], "project_path": str(other)}
        )
    with pytest.raises(ValueError, match="portable key"):
        catalog.normalize_context(
            {"project_id": item["project_id"], "portable_key": "git_" + "f" * 64}
        )


def test_local_path_git_remote_is_not_treated_as_portable(tmp_path, monkeypatch):
    (tmp_path / ".git").mkdir()
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *_args, **_kwargs: git_origin(r"C:\Users\me\repo"),
    )
    assert ProjectIdentityStore.portable_key(tmp_path) is None


def test_catalog_identity_batch_uses_one_database_connection(tmp_path, monkeypatch):
    projects = []
    for index in range(25):
        project = tmp_path / f"project-{index}"
        project.mkdir()
        (project / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
        projects.append(project)
    monkeypatch.setattr(
        subprocess, "run", lambda *_args, **_kwargs: subprocess.CompletedProcess([], 1, "", "")
    )
    store = ProjectIdentityStore(tmp_path / "identities.sqlite")
    original_connect = store._connect
    connections = 0

    def counted_connect():
        nonlocal connections
        connections += 1
        return original_connect()

    monkeypatch.setattr(store, "_connect", counted_connect)
    identities = store.get_or_create_many(projects)

    assert len(identities) == 25
    assert connections == 1


def test_portable_origin_probe_is_cached_once_per_git_repository(tmp_path, monkeypatch):
    repository = tmp_path / "repo"
    first = repository / "packages" / "one"
    second = repository / "packages" / "two"
    first.mkdir(parents=True)
    second.mkdir(parents=True)
    (repository / ".git").mkdir()
    calls = 0

    def probe(*_args, **_kwargs):
        nonlocal calls
        calls += 1
        return git_origin("https://example.com/team/mono.git")

    monkeypatch.setattr(subprocess, "run", probe)
    store = ProjectIdentityStore(tmp_path / "identities.sqlite")
    identities = store.get_or_create_many([first, second])

    assert calls == 1
    assert identities[str(first.resolve())]["portable_key"] == (
        identities[str(second.resolve())]["portable_key"]
    )


def test_external_project_reference_requires_and_then_uses_explicit_binding(
    tmp_path, monkeypatch
):
    source = tmp_path / "source"
    local = tmp_path / "local"
    source.mkdir()
    local.mkdir()
    (source / ".git").mkdir()
    (local / ".git").mkdir()
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *_args, **_kwargs: git_origin("https://example.com/team/shared.git"),
    )
    source_store = ProjectIdentityStore(tmp_path / "source.sqlite")
    local_store = ProjectIdentityStore(tmp_path / "local.sqlite")
    source_identity = source_store.get_or_create(source)
    local_identity = local_store.get_or_create(local)
    catalog = ProjectCatalog([tmp_path], local, identity_store=local_store)

    with pytest.raises(ValueError, match="explicit local binding"):
        catalog.resolve_project(
            project_id=source_identity["project_id"],
            project_host_id=source_store.host_id(),
            portable_key=source_identity["portable_key"],
        )
    binding = local_store.bind_external(
        source_host_id=source_store.host_id(),
        source_project_id=source_identity["project_id"],
        portable_key=source_identity["portable_key"],
        local_project_id=local_identity["project_id"],
    )
    reopened = ProjectIdentityStore(tmp_path / "local.sqlite")
    rebound_catalog = ProjectCatalog([tmp_path], local, identity_store=reopened)

    assert binding["local_project_id"] == local_identity["project_id"]
    assert rebound_catalog.resolve_project(
        project_id=source_identity["project_id"],
        project_host_id=source_store.host_id(),
        portable_key=source_identity["portable_key"],
        project_path=r"Z:\old-host\shared",
    ) == local.resolve()
    assert reopened.bindings()[0]["source_project_id"] == source_identity["project_id"]
    with pytest.raises(ValueError, match="portable key changed"):
        rebound_catalog.resolve_project(
            project_id=source_identity["project_id"],
            project_host_id=source_store.host_id(),
            portable_key="git_" + "0" * 64,
        )
    removed = reopened.delete_binding(
        source_store.host_id(), source_identity["project_id"]
    )
    assert removed is not None
    assert [event["action"] for event in reopened.binding_events()] == [
        "delete_project_binding",
        "set_project_binding",
    ]
    with pytest.raises(ValueError, match="explicit local binding"):
        rebound_catalog.resolve_project(
            project_id=source_identity["project_id"],
            project_host_id=source_store.host_id(),
            portable_key=source_identity["portable_key"],
        )

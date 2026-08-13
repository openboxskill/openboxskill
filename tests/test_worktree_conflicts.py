"""Stack conflict preview, isolated conflict resolution, and check recovery."""

import subprocess
from pathlib import Path

import pytest

from core.worktrees import WorktreeDirtyError, WorktreeError, WorktreeManager


def _git(path, *arguments):
    return subprocess.run(
        ["git", "-C", str(path), *arguments],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _stack_repository(tmp_path):
    """Repo with main + stack-1 + stack-2 pushed to a local bare origin."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Bigbox Test")
    (repo / "file.txt").write_text("base\n", encoding="utf-8")
    _git(repo, "add", "file.txt")
    _git(repo, "commit", "-qm", "initial")
    _git(repo, "branch", "-M", "main")
    _git(repo, "checkout", "-qb", "stack-1")
    (repo / "file.txt").write_text("stack one\n", encoding="utf-8")
    (repo / "a1.txt").write_text("layer one\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "layer one")
    _git(repo, "checkout", "-qb", "stack-2")
    (repo / "a2.txt").write_text("layer two\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "layer two")
    _git(repo, "checkout", "-q", "main")
    bare = tmp_path / "remote.git"
    subprocess.run(
        ["git", "init", "--bare", "-q", str(bare)],
        check=True, capture_output=True, text=True,
    )
    _git(repo, "remote", "add", "origin", str(bare))
    _git(repo, "push", "-q", "origin", "main", "stack-1", "stack-2")
    return repo, bare


def _move_main(repo):
    (repo / "file.txt").write_text("conflicting base\n", encoding="utf-8")
    _git(repo, "commit", "-qam", "base moves")
    _git(repo, "push", "-q", "origin", "main")


def _head(repo, branch):
    return _git(repo, "rev-parse", branch).casefold()


def _stack(oid_one, oid_two):
    entries = [
        {
            "id": f"STACK_ENTRY_{position}", "position": position,
            "number": 100 + position,
            "url": f"https://github.com/acme/repo/pull/{100 + position}",
            "title": f"Layer {position}", "state": "OPEN",
            "head": head, "head_oid": oid, "base": base,
            "head_repository": "acme/repo",
        }
        for position, (head, oid, base) in enumerate(
            (("stack-1", oid_one, "main"), ("stack-2", oid_two, "stack-1")),
            start=1,
        )
    ]
    return {
        "id": "PRSTACK_native", "number": 9, "base": "main", "size": 2,
        "current_position": 1, "repository": "acme/repo", "entries": entries,
    }


def _status(worktree_id, number, head, head_oid, base, **overrides):
    status = {
        "worktree_id": worktree_id,
        "repository": "acme/repo", "number": number,
        "title": f"Layer {number - 100}", "state": "OPEN",
        "head": head, "head_oid": head_oid, "base": base,
        "merge_state": "CLEAN", "cross_repository": False,
        "head_repository": "acme/repo", "head_remote_bound": True,
    }
    status.update(overrides)
    return status


@pytest.fixture
def stack_setup(tmp_path):
    repo, bare = _stack_repository(tmp_path)
    manager = WorktreeManager(
        tmp_path / "managed", tmp_path / "worktrees.sqlite",
        allowed_project_roots=[repo],
    )
    created = [
        manager.create(
            owner_type="task", owner_id=f"layer-{number}",
            execution_id=f"execution-{number}", project_path=repo,
        )
        for number in (1, 2)
    ]
    oid_one, oid_two = _head(repo, "stack-1"), _head(repo, "stack-2")
    return repo, bare, manager, created, oid_one, oid_two


def _patch_github(monkeypatch, manager, created, oid_one, oid_two, *, statuses=None):
    def github_context(worktree_id, _remote):
        record = manager.get(worktree_id)
        return record, Path(record["worktree_path"]), "gh-test", "acme/repo"

    if statuses is None:
        statuses = {
            created[0]["worktree_id"]: _status(
                created[0]["worktree_id"], 101, "stack-1", oid_one, "main"
            ),
            created[1]["worktree_id"]: _status(
                created[1]["worktree_id"], 102, "stack-2", oid_two, "stack-1"
            ),
        }
    monkeypatch.setattr(manager, "_github_context", github_context)
    monkeypatch.setattr(
        manager, "_pull_request_status_from_context",
        lambda **kwargs: statuses[kwargs["record"]["worktree_id"]],
    )
    monkeypatch.setattr(
        manager, "_bind_pull_request_head_remote",
        lambda pull_request, **_kwargs: pull_request,
    )
    monkeypatch.setattr(
        manager, "_pull_request_native_stack",
        lambda **_kwargs: _stack(oid_one, oid_two),
    )
    monkeypatch.setattr(manager, "_merge_queue_entry", lambda **_kwargs: None)
    return statuses


def _items(created, oid_one, oid_two):
    return [
        {"worktree_id": created[0]["worktree_id"], "expected_head_oid": oid_one},
        {"worktree_id": created[1]["worktree_id"], "expected_head_oid": oid_two},
    ]


def test_clean_stack_preview_is_fully_auto_replayable(monkeypatch, stack_setup):
    _repo, _bare, manager, created, oid_one, oid_two = stack_setup
    _patch_github(monkeypatch, manager, created, oid_one, oid_two)

    preview = manager.pull_request_stack_conflict_preview(
        _items(created, oid_one, oid_two)
    )

    assert preview["writes"] == "none"
    assert preview["clean"] == 2 and preview["conflicted"] == 0
    assert preview["auto_replayable"] == [1, 2]
    for entry in preview["entries"]:
        assert entry["status"] == "clean" and entry["auto_replay"] is True
        assert entry["conflicted_files"] == []
        assert entry["base_oid"] and entry["head_oid"]
        assert "update_pull_request_branch" in entry["planned_command"]
    assert preview["entries"][1]["incoming_files"] == []


def test_bottom_conflict_blocks_upper_layers_and_lists_files(
    monkeypatch, stack_setup
):
    repo, _bare, manager, created, oid_one, oid_two = stack_setup
    _move_main(repo)
    _patch_github(monkeypatch, manager, created, oid_one, oid_two)

    preview = manager.pull_request_stack_conflict_preview(
        _items(created, oid_one, oid_two)
    )

    bottom, upper = preview["entries"]
    assert bottom["status"] == "conflicted"
    assert bottom["conflicted_files"] == ["file.txt"]
    assert bottom["auto_replay"] is False
    assert "file.txt" in bottom["incoming_files"]
    assert upper["status"] == "blocked"
    assert upper["blocked_by_position"] == 1
    assert (preview["clean"], preview["conflicted"], preview["blocked"]) == (0, 1, 1)


def test_preview_fails_closed_on_expected_head_drift(monkeypatch, stack_setup):
    _repo, _bare, manager, created, oid_one, oid_two = stack_setup
    _patch_github(monkeypatch, manager, created, oid_one, oid_two)
    items = _items(created, oid_one, oid_two)
    items[1]["expected_head_oid"] = "f" * 40

    with pytest.raises(WorktreeError, match="changed after preview"):
        manager.pull_request_stack_conflict_preview(items)


def test_preview_fails_closed_on_remote_head_drift(monkeypatch, stack_setup):
    repo, _bare, manager, created, oid_one, oid_two = stack_setup
    _patch_github(monkeypatch, manager, created, oid_one, oid_two)
    _git(repo, "checkout", "-q", "stack-2")
    (repo / "a2.txt").write_text("layer two moved\n", encoding="utf-8")
    _git(repo, "commit", "-qam", "layer two moves")
    _git(repo, "push", "-q", "origin", "stack-2")
    _git(repo, "checkout", "-q", "main")

    with pytest.raises(WorktreeError, match="changed on its remote"):
        manager.pull_request_stack_conflict_preview(
            _items(created, oid_one, oid_two)
        )


def test_preview_rejects_unbound_dirty_and_unbound_fork_entries(
    monkeypatch, stack_setup
):
    _repo, _bare, manager, created, oid_one, oid_two = stack_setup
    _patch_github(monkeypatch, manager, created, oid_one, oid_two)

    unbound = _items(created, oid_one, oid_two)
    unbound[0]["worktree_id"] = "worktree_" + "0" * 32
    with pytest.raises(KeyError):
        manager.pull_request_stack_conflict_preview(unbound)

    worktree_path = Path(created[0]["worktree_path"])
    (worktree_path / "scratch.txt").write_text("dirty\n", encoding="utf-8")
    with pytest.raises(WorktreeDirtyError):
        manager.pull_request_stack_conflict_preview(
            _items(created, oid_one, oid_two)
        )
    (worktree_path / "scratch.txt").unlink()

    statuses = _patch_github(monkeypatch, manager, created, oid_one, oid_two)
    statuses[created[0]["worktree_id"]] = _status(
        created[0]["worktree_id"], 101, "stack-1", oid_one, "main",
        cross_repository=True, head_repository="contributor/repo",
        head_remote_bound=False,
    )
    fork_stack = _stack(oid_one, oid_two)
    fork_stack["entries"][0]["head_repository"] = "contributor/repo"
    monkeypatch.setattr(
        manager, "_pull_request_native_stack", lambda **_kwargs: fork_stack
    )
    with pytest.raises(WorktreeError, match="explicit head remote"):
        manager.pull_request_stack_conflict_preview(
            _items(created, oid_one, oid_two)
        )


def _conflict_workspace(monkeypatch, stack_setup):
    repo, _bare, manager, created, oid_one, oid_two = stack_setup
    _move_main(repo)
    _patch_github(monkeypatch, manager, created, oid_one, oid_two)
    opened = manager.open_pull_request_conflict_workspace(
        created[0]["worktree_id"]
    )
    return repo, manager, created, oid_one, opened


def test_conflict_workspace_materializes_base_ours_theirs_blocks(
    monkeypatch, stack_setup
):
    repo, manager, created, oid_one, opened = _conflict_workspace(
        monkeypatch, stack_setup
    )

    assert opened["head_oid"] == oid_one
    assert opened["base_oid"] == _head(repo, "main")
    files = opened["conflicted_files"]
    assert [item["path"] for item in files] == ["file.txt"]
    hunk = files[0]["hunks"][0]
    assert hunk["ours"] == ["stack one"]
    assert hunk["theirs"] == ["conflicting base"]
    assert hunk["base"] == ["base"]
    assert hunk["closed"] is True

    user_worktree = Path(created[0]["worktree_path"])
    assert (user_worktree / "file.txt").read_text(encoding="utf-8") == "base\n"
    assert not _git(user_worktree, "status", "--porcelain")

    reused = manager.open_pull_request_conflict_workspace(
        created[0]["worktree_id"]
    )
    assert reused["conflict_worktree_id"] == opened["conflict_worktree_id"]
    assert [item["path"] for item in reused["conflicted_files"]] == ["file.txt"]


def _stage_resolution(opened, content="resolved\n"):
    workspace = Path(opened["path"])
    (workspace / "file.txt").write_text(content, encoding="utf-8")
    _git(workspace, "add", "file.txt")
    return workspace


def test_resolve_rejects_leftover_markers_and_failing_verification(
    monkeypatch, stack_setup
):
    _repo, manager, created, oid_one, opened = _conflict_workspace(
        monkeypatch, stack_setup
    )
    worktree_id = created[0]["worktree_id"]
    workspace = Path(opened["path"])
    _git(workspace, "add", "file.txt")  # staged with markers still inside

    with pytest.raises(WorktreeError, match="Conflict markers remain"):
        manager.resolve_pull_request_conflict(
            worktree_id,
            conflict_worktree_id=opened["conflict_worktree_id"],
            expected_head_oid=oid_one,
        )

    _stage_resolution(opened)
    with pytest.raises(WorktreeError, match="Verification command exited"):
        manager.resolve_pull_request_conflict(
            worktree_id,
            conflict_worktree_id=opened["conflict_worktree_id"],
            expected_head_oid=oid_one,
            test_command=["git", "rev-parse", "--verify", "refs/heads/missing"],
        )


def test_resolve_rejects_wrong_lineage_and_remote_drift(
    monkeypatch, stack_setup
):
    repo, manager, created, oid_one, opened = _conflict_workspace(
        monkeypatch, stack_setup
    )
    worktree_id = created[0]["worktree_id"]
    workspace = _stage_resolution(opened)

    verified = manager.resolve_pull_request_conflict(
        worktree_id,
        conflict_worktree_id=opened["conflict_worktree_id"],
        expected_head_oid=oid_one,
    )
    assert verified["pushed"] is False

    # A plain commit on top of the reviewed head is not a merge resolution.
    _git(workspace, "reset", "-q", "--hard", oid_one)
    (workspace / "file.txt").write_text("resolved plain\n", encoding="utf-8")
    _git(workspace, "add", "file.txt")
    _git(workspace, "commit", "-qm", "not a merge")
    with pytest.raises(WorktreeError, match="lineage"):
        manager.resolve_pull_request_conflict(
            worktree_id,
            conflict_worktree_id=opened["conflict_worktree_id"],
            expected_head_oid=oid_one,
        )

    # Rebuild the proper merge, then simulate the remote head moving.
    _git(workspace, "reset", "-q", "--hard", oid_one)
    subprocess.run(
        [
            "git", "-C", str(workspace), "-c", "merge.conflictStyle=diff3",
            "merge", "--no-ff", "--no-commit", opened["base_oid"],
        ],
        check=False, capture_output=True, text=True,
    )
    _stage_resolution(opened)
    manager.resolve_pull_request_conflict(
        worktree_id,
        conflict_worktree_id=opened["conflict_worktree_id"],
        expected_head_oid=oid_one,
    )

    _git(repo, "checkout", "-q", "stack-1")
    (repo / "a1.txt").write_text("layer one moved\n", encoding="utf-8")
    _git(repo, "commit", "-qam", "layer one moves")
    _git(repo, "push", "-q", "origin", "stack-1")
    _git(repo, "checkout", "-q", "main")
    with pytest.raises(WorktreeError, match="changed on its remote"):
        manager.resolve_pull_request_conflict(
            worktree_id,
            conflict_worktree_id=opened["conflict_worktree_id"],
            expected_head_oid=oid_one,
            approved=True,
        )


def test_resolve_verifies_then_pushes_only_with_explicit_approval(
    monkeypatch, stack_setup
):
    repo, bare, manager, created, oid_one, oid_two = stack_setup
    _move_main(repo)
    _patch_github(monkeypatch, manager, created, oid_one, oid_two)
    worktree_id = created[0]["worktree_id"]
    opened = manager.open_pull_request_conflict_workspace(worktree_id)
    _stage_resolution(opened)

    verified = manager.resolve_pull_request_conflict(
        worktree_id,
        conflict_worktree_id=opened["conflict_worktree_id"],
        expected_head_oid=oid_one,
    )
    assert verified["pushed"] is False
    assert verified["approval_required"] is True
    assert verified["previous_head_oid"] == oid_one
    assert _git(bare, "rev-parse", "stack-1") == oid_one  # nothing pushed yet

    pushed = manager.resolve_pull_request_conflict(
        worktree_id,
        conflict_worktree_id=opened["conflict_worktree_id"],
        expected_head_oid=oid_one,
        approved=True,
    )
    assert pushed["pushed"] is True
    assert pushed["approval_required"] is False
    new_head = pushed["new_head_oid"]
    assert new_head != oid_one
    assert _git(bare, "rev-parse", "stack-1") == new_head
    parents = _git(repo, "rev-list", "--parents", "-n", "1", new_head).split()
    assert parents[1] == oid_one and parents[2] == opened["base_oid"]

    audit = [
        action for action in manager.actions(worktree_id)
        if action["kind"] == "pull_request_conflict_resolve"
    ]
    assert [action["status"] for action in audit] == ["succeeded", "succeeded"]
    assert "resolved" not in str(audit[0]["arguments"])
    assert audit[1]["arguments"]["approved"] is True


def test_resolve_stack_refresh_pass_through_marks_failed_and_blocked(
    monkeypatch, stack_setup
):
    _repo, manager, created, oid_one, opened = _conflict_workspace(
        monkeypatch, stack_setup
    )
    _stage_resolution(opened)
    refresh_result = {
        "items": [
            {"position": 2, "status": "failed", "error": "layer two conflict"},
            {"position": 3, "status": "blocked", "blocked_by_position": 2},
        ],
        "succeeded": 0, "failed": 1, "blocked": 1,
    }
    monkeypatch.setattr(
        manager, "refresh_pull_request_stack", lambda *_a, **_k: refresh_result
    )

    pushed = manager.resolve_pull_request_conflict(
        created[0]["worktree_id"],
        conflict_worktree_id=opened["conflict_worktree_id"],
        expected_head_oid=oid_one,
        approved=True,
        refresh_items=[
            {"worktree_id": created[1]["worktree_id"], "expected_head_oid": "b" * 40}
        ],
    )

    assert pushed["pushed"] is True
    assert pushed["stack_refresh"]["failed"] == 1
    assert pushed["stack_refresh"]["blocked"] == 1
    assert pushed["stack_refresh"]["items"][1]["status"] == "blocked"


def _rebase_conflict_workspace(monkeypatch, stack_setup):
    repo, _bare, manager, created, oid_one, oid_two = stack_setup
    _move_main(repo)
    _patch_github(monkeypatch, manager, created, oid_one, oid_two)
    opened = manager.open_pull_request_conflict_workspace(
        created[0]["worktree_id"], method="rebase"
    )
    return repo, manager, created, oid_one, opened


def test_rebase_conflict_workspace_materializes_replay_conflicts(
    monkeypatch, stack_setup
):
    repo, manager, created, oid_one, opened = _rebase_conflict_workspace(
        monkeypatch, stack_setup
    )

    assert opened["method"] == "rebase"
    assert opened["head_oid"] == oid_one
    assert opened["base_oid"] == _head(repo, "main")
    files = opened["conflicted_files"]
    assert [item["path"] for item in files] == ["file.txt"]
    hunk = files[0]["hunks"][0]
    # During a replay "ours" is the new base side, "theirs" the replayed commit.
    assert hunk["ours"] == ["conflicting base"]
    assert hunk["theirs"] == ["stack one"]
    assert hunk["base"] == ["base"]
    assert hunk["closed"] is True

    user_worktree = Path(created[0]["worktree_path"])
    assert (user_worktree / "file.txt").read_text(encoding="utf-8") == "base\n"
    assert not _git(user_worktree, "status", "--porcelain")

    reused = manager.open_pull_request_conflict_workspace(
        created[0]["worktree_id"], method="rebase"
    )
    assert reused["conflict_worktree_id"] == opened["conflict_worktree_id"]
    assert [item["path"] for item in reused["conflicted_files"]] == ["file.txt"]

    with pytest.raises(ValueError, match="merge or rebase"):
        manager.open_pull_request_conflict_workspace(
            created[0]["worktree_id"], method="squash"
        )


def test_rebase_conflict_workspace_rejects_clean_replay(monkeypatch, stack_setup):
    repo, _bare, manager, created, oid_one, oid_two = stack_setup
    (repo / "other.txt").write_text("other\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "base adds a file")
    _git(repo, "push", "-q", "origin", "main")
    _patch_github(monkeypatch, manager, created, oid_one, oid_two)
    worktree_id = created[0]["worktree_id"]

    with pytest.raises(WorktreeError, match="replays cleanly"):
        manager.open_pull_request_conflict_workspace(worktree_id, method="rebase")

    # The conflict worktree is restored to the exact reviewed head for reuse.
    record = manager.for_execution(f"conflict-{worktree_id}")
    workspace = Path(record["worktree_path"])
    assert _git(workspace, "rev-parse", "HEAD").casefold() == oid_one


def test_rebase_resolve_verifies_then_pushes_linear_replay(
    monkeypatch, stack_setup
):
    repo, bare, manager, created, oid_one, oid_two = stack_setup
    _move_main(repo)
    _patch_github(monkeypatch, manager, created, oid_one, oid_two)
    worktree_id = created[0]["worktree_id"]
    opened = manager.open_pull_request_conflict_workspace(
        worktree_id, method="rebase"
    )
    _stage_resolution(opened)

    verified = manager.resolve_pull_request_conflict(
        worktree_id,
        conflict_worktree_id=opened["conflict_worktree_id"],
        expected_head_oid=oid_one,
        method="rebase",
    )
    assert verified["pushed"] is False
    assert verified["approval_required"] is True
    assert verified["method"] == "rebase"
    assert verified["previous_head_oid"] == oid_one
    assert _git(bare, "rev-parse", "stack-1") == oid_one  # nothing pushed yet

    pushed = manager.resolve_pull_request_conflict(
        worktree_id,
        conflict_worktree_id=opened["conflict_worktree_id"],
        expected_head_oid=oid_one,
        method="rebase",
        approved=True,
    )
    assert pushed["pushed"] is True
    new_head = pushed["new_head_oid"]
    assert new_head != oid_one
    assert _git(bare, "rev-parse", "stack-1") == new_head
    parents = _git(bare, "rev-list", "--parents", "-n", "1", new_head).split()
    assert parents == [new_head, opened["base_oid"]]  # linear, rooted on base
    assert not _git(bare, "rev-list", "--merges", f"{opened['base_oid']}..{new_head}")
    assert _git(bare, "show", f"{new_head}:file.txt") == "resolved"
    assert _git(bare, "show", f"{new_head}:a1.txt") == "layer one"


def test_rebase_resolve_rejects_merge_commit_and_unrooted_lineage(
    monkeypatch, stack_setup
):
    _repo, manager, created, oid_one, opened = _rebase_conflict_workspace(
        monkeypatch, stack_setup
    )
    worktree_id = created[0]["worktree_id"]
    workspace = Path(opened["path"])

    # Sneak in a merge commit instead of a linear replay.
    _git(workspace, "rebase", "--abort")
    subprocess.run(
        [
            "git", "-C", str(workspace), "-c", "merge.conflictStyle=diff3",
            "merge", "--no-ff", "--no-commit", opened["base_oid"],
        ],
        check=False, capture_output=True, text=True,
    )
    _stage_resolution(opened)
    _git(workspace, "commit", "-qm", "sneaked merge")
    with pytest.raises(WorktreeError, match="merge commits"):
        manager.resolve_pull_request_conflict(
            worktree_id,
            conflict_worktree_id=opened["conflict_worktree_id"],
            expected_head_oid=oid_one,
            method="rebase",
        )

    # A plain commit on top of the reviewed head is not rooted on the base.
    _git(workspace, "reset", "-q", "--hard", oid_one)
    (workspace / "file.txt").write_text("resolved plain\n", encoding="utf-8")
    _git(workspace, "add", "file.txt")
    _git(workspace, "commit", "-qm", "not a replay")
    with pytest.raises(WorktreeError, match="linear replay"):
        manager.resolve_pull_request_conflict(
            worktree_id,
            conflict_worktree_id=opened["conflict_worktree_id"],
            expected_head_oid=oid_one,
            method="rebase",
        )


def test_rebase_resolve_rejects_unrelated_and_non_conflict_edits(
    monkeypatch, stack_setup
):
    _repo, manager, created, oid_one, opened = _rebase_conflict_workspace(
        monkeypatch, stack_setup
    )
    worktree_id = created[0]["worktree_id"]
    workspace = Path(opened["path"])

    # Files the reviewed head never changed must not appear in the replay.
    _stage_resolution(opened)
    (workspace / "unrelated.txt").write_text("sneaked\n", encoding="utf-8")
    _git(workspace, "add", "unrelated.txt")
    with pytest.raises(WorktreeError, match="never changed"):
        manager.resolve_pull_request_conflict(
            worktree_id,
            conflict_worktree_id=opened["conflict_worktree_id"],
            expected_head_oid=oid_one,
            method="rebase",
        )

    # Non-conflicted files must stay identical to the automatic replay result.
    _git(workspace, "reset", "-q", "--hard", oid_one)
    subprocess.run(
        [
            "git", "-C", str(workspace), "-c", "merge.conflictStyle=diff3",
            "rebase", opened["base_oid"],
        ],
        check=False, capture_output=True, text=True,
    )
    _stage_resolution(opened)
    (workspace / "a1.txt").write_text("layer one edited\n", encoding="utf-8")
    _git(workspace, "add", "a1.txt")
    with pytest.raises(WorktreeError, match="outside conflicted files"):
        manager.resolve_pull_request_conflict(
            worktree_id,
            conflict_worktree_id=opened["conflict_worktree_id"],
            expected_head_oid=oid_one,
            method="rebase",
        )


def test_rebase_resolve_rejects_remote_head_drift(monkeypatch, stack_setup):
    repo, manager, created, oid_one, opened = _rebase_conflict_workspace(
        monkeypatch, stack_setup
    )
    worktree_id = created[0]["worktree_id"]
    _stage_resolution(opened)

    verified = manager.resolve_pull_request_conflict(
        worktree_id,
        conflict_worktree_id=opened["conflict_worktree_id"],
        expected_head_oid=oid_one,
        method="rebase",
    )
    assert verified["pushed"] is False

    _git(repo, "checkout", "-q", "stack-1")
    (repo / "a1.txt").write_text("layer one moved\n", encoding="utf-8")
    _git(repo, "commit", "-qam", "layer one moves")
    _git(repo, "push", "-q", "origin", "stack-1")
    _git(repo, "checkout", "-q", "main")
    with pytest.raises(WorktreeError, match="changed on its remote"):
        manager.resolve_pull_request_conflict(
            worktree_id,
            conflict_worktree_id=opened["conflict_worktree_id"],
            expected_head_oid=oid_one,
            method="rebase",
            approved=True,
        )


def test_public_check_identifies_actions_third_party_and_status_context():
    actions = WorktreeManager._public_check({
        "name": "pytest", "status": "COMPLETED", "conclusion": "FAILURE",
        "workflowName": "CI",
        "detailsUrl": "https://github.com/acme/repo/actions/runs/7",
        "completedAt": "2026-08-12T08:00:00Z",
    })
    assert actions["provider"] == "github_actions"
    assert actions["provider_basis"] == "workflow_name"
    assert actions["updated_at"] == "2026-08-12T08:00:00Z"

    actions_url = WorktreeManager._public_check({
        "name": "lint", "status": "COMPLETED", "conclusion": "SUCCESS",
        "detailsUrl": "https://github.com/acme/repo/actions/runs/8",
    })
    assert actions_url["provider"] == "github_actions"
    assert actions_url["provider_basis"] == "details_url"

    third_party = WorktreeManager._public_check({
        "name": "codecov/patch", "status": "COMPLETED", "conclusion": "FAILURE",
        "detailsUrl": "https://codecov.io/gh/acme/repo/commit/abc",
    })
    assert third_party["provider"] == "third_party_check_run"
    assert third_party["provider_basis"] == "check_run_without_actions_markers"

    context = WorktreeManager._public_check({
        "context": "ci/circleci", "state": "FAILURE",
        "targetUrl": "https://circleci.com/gh/acme/repo/1",
        "createdAt": "2026-08-12T07:00:00Z",
    })
    assert context["provider"] == "third_party_status_context"
    assert context["provider_basis"] == "commit_status_context"
    assert context["provider_name"] == "ci"
    assert context["updated_at"] == "2026-08-12T07:00:00Z"


def test_check_recovery_guides_without_faking_reruns(monkeypatch, tmp_path):
    manager = WorktreeManager(
        tmp_path / "managed", tmp_path / "worktrees.sqlite",
        allowed_project_roots=[tmp_path],
    )
    worktree_id = "worktree_" + "1" * 32
    checks = [
        {
            "name": "pytest", "status": "COMPLETED", "conclusion": "FAILURE",
            "passed": False, "url": "https://github.com/acme/repo/actions/runs/7",
            "provider": "github_actions", "provider_basis": "details_url",
            "provider_name": "CI", "updated_at": "2026-08-12T08:00:00Z",
        },
        {
            "name": "codecov/patch", "status": "COMPLETED", "conclusion": "FAILURE",
            "passed": False, "url": "https://codecov.io/gh/acme/repo/commit/abc",
            "provider": "third_party_check_run",
            "provider_basis": "check_run_without_actions_markers",
            "provider_name": "codecov/patch", "updated_at": "2026-08-12T08:01:00Z",
        },
        {
            "name": "ci/circleci", "status": "FAILURE", "conclusion": "FAILURE",
            "passed": False, "url": "https://circleci.com/gh/acme/repo/1",
            "provider": "third_party_status_context",
            "provider_basis": "commit_status_context",
            "provider_name": "ci", "updated_at": "2026-08-12T07:00:00Z",
        },
        {
            "name": "lint", "status": "COMPLETED", "conclusion": "SUCCESS",
            "passed": True, "url": "https://github.com/acme/repo/actions/runs/8",
            "provider": "github_actions", "provider_basis": "details_url",
            "provider_name": "Lint", "updated_at": "2026-08-12T08:02:00Z",
        },
    ]
    monkeypatch.setattr(
        manager, "pull_request_status",
        lambda *_a, **_k: {
            "repository": "acme/repo", "number": 101, "head_oid": "a" * 40,
            "checks": checks,
        },
    )

    result = manager.pull_request_check_recovery(worktree_id)

    assert result["failing"] == 3
    actions_item, check_run_item, context_item = result["items"]
    assert actions_item["rerun_available"] is True
    assert actions_item["action"] == "locked_actions_rerun"
    assert "run ID" in actions_item["guidance"]
    assert "SHA" in actions_item["guidance"]
    for item in (check_run_item, context_item):
        assert item["rerun_available"] is False
        assert item["rerun_performed"] is False
        assert "no rerun API" in item["guidance"]
    assert check_run_item["provider_name"] == "codecov/patch"
    assert check_run_item["url"].startswith("https://codecov.io/")
    assert check_run_item["conclusion"] == "FAILURE"
    assert check_run_item["updated_at"] == "2026-08-12T08:01:00Z"
    assert context_item["provider_name"] == "ci"

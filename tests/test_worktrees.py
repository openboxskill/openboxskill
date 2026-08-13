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


def _repository(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Bigbox Test")
    (repo / "file.txt").write_text("base\n", encoding="utf-8")
    _git(repo, "add", "file.txt")
    _git(repo, "commit", "-qm", "initial")
    return repo


def test_managed_worktree_is_isolated_reused_and_safely_removed(tmp_path):
    repo = _repository(tmp_path)
    manager = WorktreeManager(
        tmp_path / "managed",
        tmp_path / "worktrees.sqlite",
        allowed_project_roots=[repo],
    )
    created = manager.create(
        owner_type="task",
        owner_id="thread-1",
        execution_id="execution-1",
        project_path=repo,
    )
    reused = manager.create(
        owner_type="task",
        owner_id="thread-1",
        execution_id="execution-1",
        project_path=repo,
    )

    worktree = created["worktree_path"]
    assert created["status"] == "active"
    assert reused["worktree_id"] == created["worktree_id"]
    assert (repo / "file.txt").read_text(encoding="utf-8") == "base\n"

    worktree_path = Path(worktree)
    (worktree_path / "file.txt").write_text("changed\n", encoding="utf-8")
    with pytest.raises(WorktreeDirtyError, match="preserved"):
        manager.remove(created["worktree_id"])
    _git(worktree_path, "restore", "file.txt")
    removed = manager.remove(created["worktree_id"], delete_branch=True)
    assert removed["status"] == "removed"
    assert not worktree_path.exists()


def test_worktree_rejects_unauthorized_project(tmp_path):
    repo = _repository(tmp_path)
    manager = WorktreeManager(
        tmp_path / "managed",
        tmp_path / "worktrees.sqlite",
        allowed_project_roots=[tmp_path / "allowed"],
    )

    with pytest.raises(PermissionError, match="authorized roots"):
        manager.create(
            owner_type="task",
            owner_id="thread-1",
            execution_id="execution-1",
            project_path=repo,
        )


def test_missing_worktree_is_reconciled_without_breaking_list(tmp_path):
    repo = _repository(tmp_path)
    manager = WorktreeManager(
        tmp_path / "managed",
        tmp_path / "worktrees.sqlite",
        allowed_project_roots=[repo],
    )
    created = manager.create(
        owner_type="task",
        owner_id="thread-missing",
        execution_id="execution-missing",
        project_path=repo,
    )
    _git(repo, "worktree", "remove", created["worktree_path"])

    reconciled = manager.get(created["worktree_id"])

    assert reconciled["status"] == "missing"
    assert reconciled["dirty"] is False
    assert manager.list()[0]["status"] == "missing"
    with pytest.raises(WorktreeError, match="already owns a missing worktree"):
        manager.create(
            owner_type="task",
            owner_id="thread-missing",
            execution_id="execution-missing",
            project_path=repo,
        )


def test_structured_status_diff_stage_unstage_commit_and_push(tmp_path):
    repo = _repository(tmp_path)
    bare = tmp_path / "remote.git"
    subprocess.run(
        ["git", "init", "--bare", "-q", str(bare)],
        check=True,
        capture_output=True,
        text=True,
    )
    _git(repo, "remote", "add", "origin", str(bare))
    manager = WorktreeManager(
        tmp_path / "managed",
        tmp_path / "worktrees.sqlite",
        allowed_project_roots=[repo],
    )
    created = manager.create(
        owner_type="task",
        owner_id="delivery",
        execution_id="delivery-1",
        project_path=repo,
    )
    worktree = Path(created["worktree_path"])
    changed = worktree / "file with spaces.txt"
    changed.write_text("delivery\n", encoding="utf-8")

    status = manager.status(created["worktree_id"])
    diff = manager.diff(created["worktree_id"])

    assert status["dirty"] is True
    assert status["files"][0]["path"] == "file with spaces.txt"
    assert diff["staged"] is False

    staged = manager.stage(created["worktree_id"], ["file with spaces.txt"])
    assert staged["status"] == "succeeded"
    assert "file with spaces.txt" in manager.diff(
        created["worktree_id"], staged=True
    )["patch"]
    manager.unstage(created["worktree_id"], ["file with spaces.txt"])
    assert manager.diff(created["worktree_id"], staged=True)["patch"] == ""
    manager.stage(created["worktree_id"], ["file with spaces.txt"])
    committed = manager.commit(created["worktree_id"], "Add delivery evidence")
    assert committed["head"] != committed["previous_head"]
    pushed = manager.push(created["worktree_id"])
    assert pushed["branch"] == created["branch"]
    assert _git(bare, "rev-parse", created["branch"]) == committed["head"]
    assert [action["kind"] for action in manager.actions(created["worktree_id"])] == [
        "stage",
        "unstage",
        "stage",
        "commit",
        "push",
    ]
    assert all(
        action["status"] == "succeeded"
        for action in manager.actions(created["worktree_id"])
    )


def test_structured_git_rejects_implicit_or_escaping_paths_and_audits_failures(
    tmp_path,
):
    repo = _repository(tmp_path)
    manager = WorktreeManager(
        tmp_path / "managed",
        tmp_path / "worktrees.sqlite",
        allowed_project_roots=[repo],
    )
    created = manager.create(
        owner_type="task",
        owner_id="delivery",
        execution_id="delivery-2",
        project_path=repo,
    )

    for paths in ([], ["../outside.txt"], [".git/config"], ["--all"]):
        with pytest.raises(ValueError):
            manager.stage(created["worktree_id"], paths)
    with pytest.raises(WorktreeError):
        manager.stage(created["worktree_id"], ["missing.txt"])

    actions = manager.actions(created["worktree_id"])
    assert len(actions) == 1
    assert actions[0]["status"] == "failed"
    assert actions[0]["error_type"] == "WorktreeError"
    assert actions[0]["arguments"] == {"path_count": 1}
    assert "missing.txt" not in str(actions[0])


def test_github_remote_parser_is_strict():
    assert WorktreeManager._github_repository(
        "https://github.com/openai/codex.git"
    ) == "openai/codex"
    assert WorktreeManager._github_repository(
        "git@github.com:openai/codex.git"
    ) == "openai/codex"
    assert WorktreeManager._github_repository(
        "https://example.com/openai/codex.git"
    ) is None


def test_pull_request_uses_gh_without_persisting_body_or_putting_it_in_arguments(
    monkeypatch,
    tmp_path,
):
    repo = _repository(tmp_path)
    _git(repo, "remote", "add", "origin", "https://github.com/openai/codex.git")
    manager = WorktreeManager(
        tmp_path / "managed",
        tmp_path / "worktrees.sqlite",
        allowed_project_roots=[repo],
    )
    created = manager.create(
        owner_type="task",
        owner_id="pull-request",
        execution_id="pull-request-1",
        project_path=repo,
    )
    original = WorktreeManager._command
    captured = {}

    def command(cwd, arguments, *, stdin=None):
        if arguments[0] == "gh-test":
            captured.update(arguments=arguments, stdin=stdin)
            return "https://github.com/openai/codex/pull/123\n"
        return original(cwd, arguments, stdin=stdin)

    monkeypatch.setattr("core.worktrees.shutil.which", lambda _name: "gh-test")
    monkeypatch.setattr(WorktreeManager, "_command", staticmethod(command))

    result = manager.create_pull_request(
        created["worktree_id"],
        title="Structured delivery",
        body="private body marker",
        base="main",
        draft=True,
    )

    assert result["url"].endswith("/pull/123")
    assert "private body marker" not in " ".join(captured["arguments"])
    assert captured["stdin"] == "private body marker"
    audit = manager.actions(created["worktree_id"])[0]
    assert "private body marker" not in str(audit)
    assert audit["arguments"]["body_characters"] == len("private body marker")


def _pull_request_payload(branch, *, state="OPEN", head="a" * 40, checks=None):
    return {
        "id": "PR_kwDOTest123",
        "number": 123,
        "url": "https://github.com/openai/codex/pull/123",
        "title": "Structured delivery",
        "state": state,
        "isDraft": False,
        "mergeStateStatus": "CLEAN",
        "reviewDecision": "APPROVED",
        "headRefName": branch,
        "headRefOid": head,
        "headRepository": {"nameWithOwner": "openai/codex"},
        "headRepositoryOwner": {"login": "openai"},
        "isCrossRepository": False,
        "maintainerCanModify": True,
        "baseRefName": "main",
        "updatedAt": "2026-08-12T00:00:00Z",
        "mergedAt": "2026-08-12T00:01:00Z" if state == "MERGED" else None,
        "reviews": [{"author": {"login": "reviewer"}, "state": "APPROVED",
                     "submittedAt": "2026-08-12T00:00:00Z", "body": "looks good"}],
        "comments": [{"author": {"login": "reviewer"},
                      "createdAt": "2026-08-12T00:00:00Z",
                      "updatedAt": "2026-08-12T00:00:00Z", "body": "comment"}],
        "statusCheckRollup": checks if checks is not None else [{
            "name": "tests", "status": "COMPLETED", "conclusion": "SUCCESS",
            "detailsUrl": "https://github.com/openai/codex/actions/runs/1",
        }],
        "reviewRequests": [
            {"login": "next-reviewer"},
            {"slug": "maintainers", "organization": {"login": "openai"}},
        ],
        "labels": [{"name": "ready"}],
        "milestone": {"title": "v1"},
        "autoMergeRequest": None,
    }


def _review_details_payload(*, resolved=False, viewed=False, stack=None, stack_entry=None):
    return {
        "data": {"repository": {"pullRequest": {
            "id": "PR_kwDOTest123",
            "reviewThreads": {
                "nodes": [{
                    "id": "PRRT_thread123", "isResolved": resolved,
                    "isOutdated": False, "path": "src/demo.py", "line": 12,
                    "startLine": 10, "subjectType": "LINE",
                    "viewerCanReply": True, "viewerCanResolve": not resolved,
                    "viewerCanUnresolve": resolved,
                    "resolvedBy": {"login": "reviewer"} if resolved else None,
                    "comments": {
                        "nodes": [{
                            "id": "PRRC_comment123", "body": "inline",
                            "author": {"login": "inline-reviewer"},
                            "createdAt": "2026-08-12T00:00:00Z",
                            "updatedAt": "2026-08-12T00:00:00Z", "replyTo": None,
                        }],
                        "pageInfo": {"hasNextPage": False, "endCursor": None},
                    },
                }],
                "pageInfo": {"hasNextPage": False, "endCursor": None},
            },
            "files": {
                "nodes": [{
                    "path": "src/demo.py", "additions": 4, "deletions": 1,
                    "changeType": "MODIFIED",
                    "viewerViewedState": "VIEWED" if viewed else "UNVIEWED",
                }],
                "pageInfo": {"hasNextPage": False, "endCursor": None},
            },
            "stack": stack, "stackEntry": stack_entry,
        }}},
    }


def test_fork_pull_request_creation_derives_qualified_head_from_git_remote(
    monkeypatch, tmp_path
):
    repo = _repository(tmp_path)
    _git(repo, "remote", "add", "upstream", "https://github.com/openai/codex.git")
    _git(repo, "remote", "add", "origin", "https://github.com/contributor/codex.git")
    manager = WorktreeManager(
        tmp_path / "managed", tmp_path / "worktrees.sqlite",
        allowed_project_roots=[repo],
    )
    created = manager.create(
        owner_type="task", owner_id="fork-create", execution_id="fork-create",
        project_path=repo,
    )
    original = WorktreeManager._command
    captured = []

    def command(cwd, arguments, *, stdin=None):
        if arguments[0] == "gh-test":
            captured.extend(arguments)
            return "https://github.com/openai/codex/pull/124"
        return original(cwd, arguments, stdin=stdin)

    monkeypatch.setattr("core.worktrees.shutil.which", lambda _name: "gh-test")
    monkeypatch.setattr(WorktreeManager, "_command", staticmethod(command))

    manager.create_pull_request(
        created["worktree_id"], title="Fork delivery", remote="upstream",
        head_remote="origin",
    )

    head_index = captured.index("--head")
    assert captured[head_index + 1] == f"contributor:{created['branch']}"
    repo_index = captured.index("--repo")
    assert captured[repo_index + 1] == "openai/codex"
    audit = manager.actions(created["worktree_id"])[0]
    assert audit["arguments"]["head_repository"] == "contributor/codex"


def test_pull_request_status_projects_reviews_and_checks_without_audit(monkeypatch, tmp_path):
    repo = _repository(tmp_path)
    _git(repo, "remote", "add", "origin", "https://github.com/openai/codex.git")
    manager = WorktreeManager(tmp_path / "managed", tmp_path / "worktrees.sqlite",
                              allowed_project_roots=[repo])
    created = manager.create(owner_type="task", owner_id="review", execution_id="review-1",
                             project_path=repo)
    original = WorktreeManager._command
    captured = []

    def command(cwd, arguments, *, stdin=None):
        if arguments[0] == "gh-test":
            captured.append(arguments)
            if arguments[1:3] == ["api", "graphql"]:
                if "reviewThreads" in " ".join(arguments):
                    return __import__("json").dumps(_review_details_payload())
                return __import__("json").dumps({
                    "data": {"repository": {"pullRequest": {"mergeQueueEntry": None}}}
                })
            payload = _pull_request_payload(created["branch"], checks=[
                {"name": "tests", "status": "COMPLETED", "conclusion": "SUCCESS"},
                {"context": "deploy", "state": "PENDING"},
            ])
            payload["comments"] = payload["comments"] * 101
            payload["comments"][0]["body"] = "x" * 5_000
            return __import__("json").dumps(payload)
        return original(cwd, arguments, stdin=stdin)

    monkeypatch.setattr("core.worktrees.shutil.which", lambda _name: "gh-test")
    monkeypatch.setattr(WorktreeManager, "_command", staticmethod(command))

    result = manager.pull_request_status(created["worktree_id"])

    assert result["number"] == 123
    assert result["checks_passed"] is False
    assert result["checks"][0]["passed"] is True
    assert result["checks"][1]["passed"] is False
    assert len(result["comments"]) == 100
    assert len(result["comments"][0]["body"]) == 4_000
    assert result["review_threads"][0]["path"] == "src/demo.py"
    assert result["review_threads"][0]["line"] == 12
    assert result["review_threads"][0]["comments"][0]["body"] == "inline"
    assert result["files"][0]["viewed"] is False
    assert result["review_requests"] == ["next-reviewer", "openai/maintainers"]
    assert result["labels"] == ["ready"]
    assert result["milestone"] == "v1"
    assert result["head_repository"] == "openai/codex"
    assert result["cross_repository"] is False
    assert result["head_remote_bound"] is True
    assert result["auto_merge_requested"] is False
    assert result["merge_queue"] is None
    assert captured[0][3] == created["branch"]
    assert manager.actions(created["worktree_id"]) == []


def test_pull_request_update_and_head_bound_merge_are_value_free(monkeypatch, tmp_path):
    repo = _repository(tmp_path)
    _git(repo, "remote", "add", "origin", "https://github.com/openai/codex.git")
    manager = WorktreeManager(tmp_path / "managed", tmp_path / "worktrees.sqlite",
                              allowed_project_roots=[repo])
    created = manager.create(owner_type="task", owner_id="review", execution_id="review-2",
                             project_path=repo)
    original = WorktreeManager._command
    commands = []
    merged = False

    def command(cwd, arguments, *, stdin=None):
        nonlocal merged
        if arguments[0] != "gh-test":
            return original(cwd, arguments, stdin=stdin)
        commands.append((arguments, stdin))
        if arguments[1] == "api":
            return "[]"
        if arguments[1:3] == ["pr", "view"]:
            return __import__("json").dumps(
                _pull_request_payload(created["branch"], state="MERGED" if merged else "OPEN")
            )
        if arguments[1:3] == ["pr", "merge"]:
            merged = True
        return ""

    monkeypatch.setattr("core.worktrees.shutil.which", lambda _name: "gh-test")
    monkeypatch.setattr(WorktreeManager, "_command", staticmethod(command))

    updated = manager.update_pull_request(
        created["worktree_id"], title="New title", body="private body marker", base="release"
    )
    merged_result = manager.merge_pull_request(
        created["worktree_id"], expected_head_oid="a" * 40,
        method="squash", delete_branch=True,
    )

    edit = next(item for item in commands if item[0][1:3] == ["pr", "edit"])
    merge = next(item for item in commands if item[0][1:3] == ["pr", "merge"])
    assert edit[1] == "private body marker"
    assert "private body marker" not in " ".join(edit[0])
    assert "--match-head-commit" in merge[0]
    assert "a" * 40 in merge[0]
    assert "--admin" not in merge[0]
    assert "--delete-branch" in merge[0]
    assert updated["changed"] is True
    assert merged_result["state"] == "MERGED"
    audit = manager.actions(created["worktree_id"])
    assert [item["kind"] for item in audit] == ["pull_request_update", "pull_request_merge"]
    assert "private body marker" not in str(audit)
    assert "New title" not in str(audit)


def test_pull_request_collaboration_update_is_head_bound_and_value_free(
    monkeypatch, tmp_path
):
    repo = _repository(tmp_path)
    _git(repo, "remote", "add", "origin", "https://github.com/openai/codex.git")
    manager = WorktreeManager(
        tmp_path / "managed", tmp_path / "worktrees.sqlite",
        allowed_project_roots=[repo],
    )
    created = manager.create(
        owner_type="task", owner_id="review", execution_id="review-collaboration",
        project_path=repo,
    )
    original = WorktreeManager._command
    commands = []

    def command(cwd, arguments, *, stdin=None):
        if arguments[0] != "gh-test":
            return original(cwd, arguments, stdin=stdin)
        commands.append(arguments)
        if arguments[1:3] == ["api", "graphql"]:
            if "reviewThreads" in " ".join(arguments):
                return __import__("json").dumps(_review_details_payload())
            return __import__("json").dumps({
                "data": {"repository": {"pullRequest": {"mergeQueueEntry": None}}}
            })
        if arguments[1] == "api":
            return "[]"
        if arguments[1:3] == ["pr", "view"]:
            return __import__("json").dumps(_pull_request_payload(created["branch"]))
        return ""

    monkeypatch.setattr("core.worktrees.shutil.which", lambda _name: "gh-test")
    monkeypatch.setattr(WorktreeManager, "_command", staticmethod(command))

    result = manager.update_pull_request_collaboration(
        created["worktree_id"], expected_head_oid="a" * 40,
        add_reviewers=["alice", "openai/platform"], remove_reviewers=["bob"],
        add_labels=["release-ready"], remove_labels=["waiting"], milestone="v1.1",
    )

    edit = next(item for item in commands if item[1:3] == ["pr", "edit"])
    assert edit.count("--add-reviewer") == 2
    assert edit.count("--remove-reviewer") == 1
    assert edit.count("--add-label") == 1
    assert edit.count("--remove-label") == 1
    assert edit[-2:] == ["--milestone", "v1.1"]
    assert result["changed"] is True
    audit = manager.actions(created["worktree_id"])[0]
    assert audit["kind"] == "pull_request_collaboration_update"
    assert audit["arguments"]["add_reviewer_count"] == 2
    for private_value in ("alice", "openai/platform", "bob", "release-ready", "waiting", "v1.1"):
        assert private_value not in str(audit)


def test_pull_request_collaboration_rejects_fork_and_audits_failure(monkeypatch, tmp_path):
    repo = _repository(tmp_path)
    _git(repo, "remote", "add", "origin", "https://github.com/openai/codex.git")
    manager = WorktreeManager(
        tmp_path / "managed", tmp_path / "worktrees.sqlite",
        allowed_project_roots=[repo],
    )
    created = manager.create(
        owner_type="task", owner_id="fork", execution_id="review-fork", project_path=repo
    )
    original = WorktreeManager._command

    def command(cwd, arguments, *, stdin=None):
        if arguments[0] != "gh-test":
            return original(cwd, arguments, stdin=stdin)
        if arguments[1] == "api":
            return "[]"
        payload = _pull_request_payload(created["branch"])
        payload["headRepository"] = {"nameWithOwner": "contributor/codex"}
        payload["headRepositoryOwner"] = {"login": "contributor"}
        payload["isCrossRepository"] = True
        return __import__("json").dumps(payload)

    monkeypatch.setattr("core.worktrees.shutil.which", lambda _name: "gh-test")
    monkeypatch.setattr(WorktreeManager, "_command", staticmethod(command))

    with pytest.raises(WorktreeError, match="explicit head remote binding"):
        manager.update_pull_request_collaboration(
            created["worktree_id"], expected_head_oid="a" * 40,
            add_reviewers=["alice"],
        )
    with pytest.raises(WorktreeError, match="explicit head remote binding"):
        manager.update_pull_request(created["worktree_id"], title="Blocked fork edit")
    with pytest.raises(WorktreeError, match="explicit head remote binding"):
        manager.merge_pull_request(
            created["worktree_id"], expected_head_oid="a" * 40,
        )

    audit = manager.actions(created["worktree_id"])
    assert [item["status"] for item in audit] == ["failed", "failed", "failed"]
    assert [item["kind"] for item in audit] == [
        "pull_request_collaboration_update", "pull_request_update", "pull_request_merge",
    ]
    assert "alice" not in str(audit)
    assert "Blocked fork edit" not in str(audit)


def test_fork_pull_request_writes_require_matching_explicit_head_remote(
    monkeypatch, tmp_path
):
    repo = _repository(tmp_path)
    _git(repo, "remote", "add", "origin", "https://github.com/openai/codex.git")
    manager = WorktreeManager(
        tmp_path / "managed", tmp_path / "worktrees.sqlite",
        allowed_project_roots=[repo],
    )
    created = manager.create(
        owner_type="task", owner_id="fork-bound", execution_id="fork-bound",
        project_path=repo,
    )
    _git(
        Path(created["worktree_path"]),
        "remote", "add", "contributor", "https://github.com/contributor/codex.git",
    )
    original = WorktreeManager._command
    commands = []
    merged = False

    def command(cwd, arguments, *, stdin=None):
        nonlocal merged
        if arguments[0] != "gh-test":
            return original(cwd, arguments, stdin=stdin)
        commands.append(arguments)
        if arguments[1:3] == ["api", "graphql"]:
            if "reviewThreads" in " ".join(arguments):
                return __import__("json").dumps(_review_details_payload())
            return __import__("json").dumps({
                "data": {"repository": {"pullRequest": {"mergeQueueEntry": None}}}
            })
        if arguments[1] == "api":
            return "[]"
        if arguments[1:3] == ["pr", "merge"]:
            merged = True
            return ""
        payload = _pull_request_payload(
            created["branch"], state="MERGED" if merged else "OPEN"
        )
        payload["headRepository"] = {"nameWithOwner": "contributor/codex"}
        payload["headRepositoryOwner"] = {"login": "contributor"}
        payload["isCrossRepository"] = True
        return __import__("json").dumps(payload)

    monkeypatch.setattr("core.worktrees.shutil.which", lambda _name: "gh-test")
    monkeypatch.setattr(WorktreeManager, "_command", staticmethod(command))

    status = manager.pull_request_status(
        created["worktree_id"], head_remote="contributor"
    )
    assert status["head_remote_bound"] is True
    assert status["head_remote"] == "contributor"

    with pytest.raises(WorktreeError, match="does not match"):
        manager.update_pull_request(
            created["worktree_id"], title="Wrong remote", head_remote="origin"
        )
    updated = manager.update_pull_request(
        created["worktree_id"], title="Bound fork", head_remote="contributor"
    )
    merged_result = manager.merge_pull_request(
        created["worktree_id"], expected_head_oid="a" * 40,
        head_remote="contributor",
    )

    assert updated["head_remote_bound"] is True
    assert merged_result["state"] == "MERGED"
    actions = manager.actions(created["worktree_id"])
    assert [item["status"] for item in actions] == ["failed", "succeeded", "succeeded"]
    assert actions[1]["arguments"]["head_remote"] == "contributor"


@pytest.mark.parametrize(("priority", "jump"), [("normal", False), ("front", True)])
def test_merge_queue_requires_repository_rule_and_never_selects_direct_strategy(
    monkeypatch, tmp_path, priority, jump
):
    repo = _repository(tmp_path)
    _git(repo, "remote", "add", "origin", "https://github.com/openai/codex.git")
    manager = WorktreeManager(
        tmp_path / "managed", tmp_path / "worktrees.sqlite",
        allowed_project_roots=[repo],
    )
    created = manager.create(
        owner_type="task", owner_id="queue", execution_id="queue-1", project_path=repo
    )
    original = WorktreeManager._command
    commands = []
    requested = False

    def command(cwd, arguments, *, stdin=None):
        nonlocal requested
        if arguments[0] != "gh-test":
            return original(cwd, arguments, stdin=stdin)
        commands.append(arguments)
        if arguments[1] == "api":
            if arguments[1:3] == ["api", "graphql"]:
                query = next(value for value in arguments if str(value).startswith("query="))
                if "enqueuePullRequest" in query:
                    requested = True
                    return __import__("json").dumps({
                        "data": {"enqueuePullRequest": {
                            "mergeQueueEntry": {"state": "AWAITING_CHECKS"}
                        }}
                    })
                entry = None
                if requested:
                    entry = {
                        "state": "AWAITING_CHECKS", "position": 2,
                        "enqueuedAt": "2026-08-12T00:02:00Z",
                        "estimatedTimeToMerge": 120,
                        "jump": jump, "solo": False,
                        "headCommit": {"oid": "a" * 40},
                    }
                return __import__("json").dumps({
                    "data": {"repository": {"pullRequest": {"mergeQueueEntry": entry}}}
                })
            if len(arguments) > 2 and str(arguments[2]).startswith("repos/"):
                return __import__("json").dumps([
                    {"type": "merge_queue", "parameters": {"merge_method": "SQUASH"}}
                ])
            return "[]"
        payload = _pull_request_payload(created["branch"], checks=[
            {"name": "tests", "status": "IN_PROGRESS", "conclusion": ""}
        ])
        payload["mergeStateStatus"] = "BLOCKED"
        return __import__("json").dumps(payload)

    monkeypatch.setattr("core.worktrees.shutil.which", lambda _name: "gh-test")
    monkeypatch.setattr(WorktreeManager, "_command", staticmethod(command))

    result = manager.enqueue_pull_request(
        created["worktree_id"], expected_head_oid="a" * 40, priority=priority
    )

    assert not any(item[1:3] == ["pr", "merge"] for item in commands)
    mutation = next(
        item for item in commands
        if item[1:3] == ["api", "graphql"]
        and any("enqueuePullRequest" in str(value) for value in item)
    )
    assert any(value == f"head={'a' * 40}" for value in mutation)
    assert any(value == "id=PR_kwDOTest123" for value in mutation)
    assert any(value == f"jump={str(jump).lower()}" for value in mutation)
    assert result["queue_requested"] is True
    assert result["queue_merge_method"] == "SQUASH"
    assert result["queue_priority"] == priority
    assert result["auto_merge_requested"] is False
    assert result["merge_queue"]["state"] == "AWAITING_CHECKS"
    assert result["merge_queue"]["position"] == 2
    assert result["merge_queue"]["jump"] is jump
    audit = manager.actions(created["worktree_id"])[0]
    assert audit["kind"] == "pull_request_enqueue"
    assert audit["status"] == "succeeded"


def test_merge_queue_missing_rule_fails_inside_audited_action(monkeypatch, tmp_path):
    repo = _repository(tmp_path)
    _git(repo, "remote", "add", "origin", "https://github.com/openai/codex.git")
    manager = WorktreeManager(
        tmp_path / "managed", tmp_path / "worktrees.sqlite",
        allowed_project_roots=[repo],
    )
    created = manager.create(
        owner_type="task", owner_id="queue", execution_id="queue-2", project_path=repo
    )
    original = WorktreeManager._command
    merge_called = False

    def command(cwd, arguments, *, stdin=None):
        nonlocal merge_called
        if arguments[0] != "gh-test":
            return original(cwd, arguments, stdin=stdin)
        if arguments[1:3] == ["pr", "merge"]:
            merge_called = True
            return ""
        if arguments[1] == "api":
            return "[]"
        return __import__("json").dumps(_pull_request_payload(created["branch"]))

    monkeypatch.setattr("core.worktrees.shutil.which", lambda _name: "gh-test")
    monkeypatch.setattr(WorktreeManager, "_command", staticmethod(command))

    with pytest.raises(WorktreeError, match="does not require a merge queue"):
        manager.enqueue_pull_request(
            created["worktree_id"], expected_head_oid="a" * 40
        )

    assert merge_called is False
    audit = manager.actions(created["worktree_id"])[0]
    assert audit["kind"] == "pull_request_enqueue"
    assert audit["status"] == "failed"


def test_queue_mutation_without_queue_entry_does_not_prove_enqueue(monkeypatch, tmp_path):
    repo = _repository(tmp_path)
    _git(repo, "remote", "add", "origin", "https://github.com/openai/codex.git")
    manager = WorktreeManager(
        tmp_path / "managed", tmp_path / "worktrees.sqlite",
        allowed_project_roots=[repo],
    )
    created = manager.create(
        owner_type="task", owner_id="queue", execution_id="queue-3", project_path=repo
    )
    original = WorktreeManager._command
    requested = False

    def command(cwd, arguments, *, stdin=None):
        nonlocal requested
        if arguments[0] != "gh-test":
            return original(cwd, arguments, stdin=stdin)
        if arguments[1:3] == ["api", "graphql"]:
            query = next(value for value in arguments if str(value).startswith("query="))
            if "enqueuePullRequest" in query:
                requested = True
                return __import__("json").dumps({
                    "data": {"enqueuePullRequest": {
                        "mergeQueueEntry": {"state": "QUEUED"}
                    }}
                })
            return __import__("json").dumps({
                "data": {"repository": {"pullRequest": {"mergeQueueEntry": None}}}
            })
        if arguments[1] == "api":
            if len(arguments) > 2 and str(arguments[2]).startswith("repos/"):
                return __import__("json").dumps([
                    {"type": "merge_queue", "parameters": {"merge_method": "MERGE"}}
                ])
            return "[]"
        return __import__("json").dumps(_pull_request_payload(created["branch"]))

    monkeypatch.setattr("core.worktrees.shutil.which", lambda _name: "gh-test")
    monkeypatch.setattr(WorktreeManager, "_command", staticmethod(command))

    with pytest.raises(WorktreeError, match="did not confirm a merge queue"):
        manager.enqueue_pull_request(
            created["worktree_id"], expected_head_oid="a" * 40
        )

    audit = manager.actions(created["worktree_id"])[0]
    assert audit["status"] == "failed"


def test_dequeue_pull_request_uses_node_id_and_confirms_queue_is_empty(
    monkeypatch, tmp_path
):
    repo = _repository(tmp_path)
    _git(repo, "remote", "add", "origin", "https://github.com/openai/codex.git")
    manager = WorktreeManager(
        tmp_path / "managed", tmp_path / "worktrees.sqlite",
        allowed_project_roots=[repo],
    )
    created = manager.create(
        owner_type="task", owner_id="queue", execution_id="queue-remove",
        project_path=repo,
    )
    original = WorktreeManager._command
    removed = False
    commands = []

    def command(cwd, arguments, *, stdin=None):
        nonlocal removed
        if arguments[0] != "gh-test":
            return original(cwd, arguments, stdin=stdin)
        commands.append(arguments)
        if arguments[1:3] == ["api", "graphql"]:
            query = next(value for value in arguments if str(value).startswith("query="))
            if "dequeuePullRequest" in query:
                removed = True
                return __import__("json").dumps({
                    "data": {"dequeuePullRequest": {
                        "mergeQueueEntry": {"state": "QUEUED"}
                    }}
                })
            entry = None if removed else {
                "state": "QUEUED", "position": 1,
                "enqueuedAt": "2026-08-12T00:02:00Z",
                "estimatedTimeToMerge": 60,
                "jump": False, "solo": False,
                "headCommit": {"oid": "a" * 40},
            }
            return __import__("json").dumps({
                "data": {"repository": {"pullRequest": {"mergeQueueEntry": entry}}}
            })
        if arguments[1] == "api":
            return "[]"
        return __import__("json").dumps(_pull_request_payload(created["branch"]))

    monkeypatch.setattr("core.worktrees.shutil.which", lambda _name: "gh-test")
    monkeypatch.setattr(WorktreeManager, "_command", staticmethod(command))

    result = manager.dequeue_pull_request(
        created["worktree_id"], expected_head_oid="a" * 40
    )

    mutation = next(
        item for item in commands
        if any("dequeuePullRequest" in str(value) for value in item)
    )
    assert "id=PR_kwDOTest123" in mutation
    assert result["queue_removed"] is True
    assert result["merge_queue"] is None
    audit = manager.actions(created["worktree_id"])[0]
    assert audit["kind"] == "pull_request_dequeue"
    assert audit["status"] == "succeeded"


def test_dequeue_pull_request_rejects_changed_head_before_mutation(monkeypatch, tmp_path):
    repo = _repository(tmp_path)
    _git(repo, "remote", "add", "origin", "https://github.com/openai/codex.git")
    manager = WorktreeManager(
        tmp_path / "managed", tmp_path / "worktrees.sqlite",
        allowed_project_roots=[repo],
    )
    created = manager.create(
        owner_type="task", owner_id="queue", execution_id="queue-remove-race",
        project_path=repo,
    )
    original = WorktreeManager._command
    mutations = []
    views = iter(["a" * 40, "b" * 40])

    def command(cwd, arguments, *, stdin=None):
        if arguments[0] != "gh-test":
            return original(cwd, arguments, stdin=stdin)
        if arguments[1:3] == ["api", "graphql"]:
            mutations.append(arguments)
            return __import__("json").dumps({})
        if arguments[1] == "api":
            return "[]"
        return __import__("json").dumps(
            _pull_request_payload(created["branch"], head=next(views))
        )

    monkeypatch.setattr("core.worktrees.shutil.which", lambda _name: "gh-test")
    monkeypatch.setattr(WorktreeManager, "_command", staticmethod(command))

    with pytest.raises(WorktreeError, match="head changed"):
        manager.dequeue_pull_request(
            created["worktree_id"], expected_head_oid="a" * 40
        )

    assert mutations == []
    assert manager.actions(created["worktree_id"])[0]["status"] == "failed"


@pytest.mark.parametrize("method", ["merge", "rebase"])
def test_update_pull_request_branch_locks_head_and_verifies_receipt(
    monkeypatch, tmp_path, method
):
    repo = _repository(tmp_path)
    _git(repo, "remote", "add", "origin", "https://github.com/openai/codex.git")
    manager = WorktreeManager(
        tmp_path / "managed", tmp_path / "worktrees.sqlite",
        allowed_project_roots=[repo],
    )
    created = manager.create(
        owner_type="task", owner_id="branch-update",
        execution_id=f"branch-update-{method}", project_path=repo,
    )
    original = WorktreeManager._command
    views = 0
    commands = []

    def command(cwd, arguments, *, stdin=None):
        nonlocal views
        if arguments[0] != "gh-test":
            return original(cwd, arguments, stdin=stdin)
        commands.append(arguments)
        if arguments[1:3] == ["api", "graphql"]:
            query = next(value for value in arguments if str(value).startswith("query="))
            if "updatePullRequestBranch" in query:
                return __import__("json").dumps({
                    "data": {"updatePullRequestBranch": {"pullRequest": {
                        "number": 123, "headRefOid": "b" * 40,
                    }}}
                })
            return __import__("json").dumps({
                "data": {"repository": {"pullRequest": {"mergeQueueEntry": None}}}
            })
        if arguments[1] == "api":
            return "[]"
        views += 1
        head = "b" * 40 if views >= 3 else "a" * 40
        return __import__("json").dumps(_pull_request_payload(created["branch"], head=head))

    monkeypatch.setattr("core.worktrees.shutil.which", lambda _name: "gh-test")
    monkeypatch.setattr(WorktreeManager, "_command", staticmethod(command))

    result = manager.update_pull_request_branch(
        created["worktree_id"], expected_head_oid="a" * 40, method=method
    )

    mutation = next(
        item for item in commands
        if any("updatePullRequestBranch" in str(value) for value in item)
    )
    assert f"head={'a' * 40}" in mutation
    assert f"method={method.upper()}" in mutation
    assert result["head_oid"] == "b" * 40
    assert result["previous_head_oid"] == "a" * 40
    assert result["local_head_stale"] is True
    assert result["changed"] is True
    assert manager.actions(created["worktree_id"])[0]["kind"] == "pull_request_branch_update"


def test_update_pull_request_branch_rejects_queued_pr_before_mutation(
    monkeypatch, tmp_path
):
    repo = _repository(tmp_path)
    _git(repo, "remote", "add", "origin", "https://github.com/openai/codex.git")
    manager = WorktreeManager(
        tmp_path / "managed", tmp_path / "worktrees.sqlite",
        allowed_project_roots=[repo],
    )
    created = manager.create(
        owner_type="task", owner_id="branch-update", execution_id="queued",
        project_path=repo,
    )
    original = WorktreeManager._command
    mutated = False

    def command(cwd, arguments, *, stdin=None):
        nonlocal mutated
        if arguments[0] != "gh-test":
            return original(cwd, arguments, stdin=stdin)
        if arguments[1:3] == ["api", "graphql"]:
            query = next(value for value in arguments if str(value).startswith("query="))
            if "updatePullRequestBranch" in query:
                mutated = True
            return __import__("json").dumps({
                "data": {"repository": {"pullRequest": {"mergeQueueEntry": {
                    "state": "QUEUED", "position": 1, "enqueuedAt": None,
                    "estimatedTimeToMerge": 30, "jump": False, "solo": False,
                    "headCommit": {"oid": "a" * 40},
                }}}}
            })
        if arguments[1] == "api":
            return "[]"
        return __import__("json").dumps(_pull_request_payload(created["branch"]))

    monkeypatch.setattr("core.worktrees.shutil.which", lambda _name: "gh-test")
    monkeypatch.setattr(WorktreeManager, "_command", staticmethod(command))

    with pytest.raises(WorktreeError, match="Remove the pull request"):
        manager.update_pull_request_branch(
            created["worktree_id"], expected_head_oid="a" * 40
        )

    assert mutated is False
    assert manager.actions(created["worktree_id"])[0]["status"] == "failed"


def test_update_pull_request_branch_rejects_post_mutation_head_mismatch(
    monkeypatch, tmp_path
):
    repo = _repository(tmp_path)
    manager = WorktreeManager(
        tmp_path / "managed", tmp_path / "worktrees.sqlite",
        allowed_project_roots=[repo],
    )
    created = manager.create(
        owner_type="task", owner_id="branch-update", execution_id="receipt-mismatch",
        project_path=repo,
    )
    record = manager.get(created["worktree_id"])
    base = {
        "number": 123, "node_id": "PR_kwDOTest123", "state": "OPEN",
        "head_oid": "a" * 40, "head_repository": "openai/codex",
        "cross_repository": False,
    }
    statuses = iter([base, base, {**base, "head_oid": "c" * 40}])
    monkeypatch.setattr(
        manager, "_github_context",
        lambda *_args: (record, Path(record["worktree_path"]), "gh-test", "openai/codex"),
    )
    monkeypatch.setattr(manager, "_pull_request_status_from_context", lambda **_kwargs: next(statuses))
    monkeypatch.setattr(manager, "_merge_queue_entry", lambda **_kwargs: None)
    monkeypatch.setattr(manager, "_mutate_pull_request_branch", lambda **_kwargs: "b" * 40)

    with pytest.raises(WorktreeError, match="receipt does not match"):
        manager.update_pull_request_branch(
            created["worktree_id"], expected_head_oid="a" * 40
        )

    assert manager.actions(created["worktree_id"])[0]["status"] == "failed"


def test_enqueue_pull_request_rejects_unconfirmed_front_priority(monkeypatch, tmp_path):
    repo = _repository(tmp_path)
    manager = WorktreeManager(
        tmp_path / "managed", tmp_path / "worktrees.sqlite",
        allowed_project_roots=[repo],
    )
    created = manager.create(
        owner_type="task", owner_id="queue", execution_id="priority-mismatch",
        project_path=repo,
    )
    record = manager.get(created["worktree_id"])
    pull_request = {
        "number": 123, "node_id": "PR_kwDOTest123", "state": "OPEN",
        "draft": False, "review_decision": "APPROVED", "head_oid": "a" * 40,
        "head_repository": "openai/codex", "cross_repository": False,
        "base": "main",
    }
    monkeypatch.setattr(
        manager, "_github_context",
        lambda *_args: (record, Path(record["worktree_path"]), "gh-test", "openai/codex"),
    )
    monkeypatch.setattr(manager, "_pull_request_status_from_context", lambda **_kwargs: pull_request)
    monkeypatch.setattr(manager, "_merge_queue_rule", lambda **_kwargs: {"merge_method": "SQUASH"})
    monkeypatch.setattr(manager, "_mutate_merge_queue", lambda **_kwargs: None)
    monkeypatch.setattr(manager, "_merge_queue_entry", lambda **_kwargs: {
        "state": "QUEUED", "position": 3, "enqueued_at": None,
        "estimated_seconds": 30, "head_oid": "a" * 40,
        "jump": False, "solo": False,
    })

    with pytest.raises(WorktreeError, match="priority does not match"):
        manager.enqueue_pull_request(
            created["worktree_id"], expected_head_oid="a" * 40, priority="front"
        )

    assert manager.actions(created["worktree_id"])[0]["status"] == "failed"


def test_pull_request_batch_status_and_collaboration_report_partial_success(
    monkeypatch, tmp_path
):
    manager = WorktreeManager(
        tmp_path / "managed", tmp_path / "worktrees.sqlite",
        allowed_project_roots=[tmp_path],
    )
    first = "worktree_" + "1" * 32
    second = "worktree_" + "2" * 32

    def status(worktree_id, **_kwargs):
        if worktree_id == second:
            raise WorktreeError("remote unavailable")
        return {"number": 11, "head_oid": "a" * 40}

    def collaborate(worktree_id, **kwargs):
        if worktree_id == second:
            raise WorktreeError("head changed after review")
        return {"number": 11, "head_oid": kwargs["expected_head_oid"], "changed": True}

    monkeypatch.setattr(manager, "pull_request_status", status)
    monkeypatch.setattr(manager, "update_pull_request_collaboration", collaborate)
    bindings = [{"worktree_id": first}, {"worktree_id": second, "remote": "upstream"}]
    read = manager.pull_request_batch_status(bindings)
    written = manager.batch_update_pull_request_collaboration([
        {**item, "expected_head_oid": "a" * 40, "add_reviewers": ["alice"]}
        for item in bindings
    ])

    assert (read["succeeded"], read["failed"]) == (1, 1)
    assert read["items"][1]["error"] == "remote unavailable"
    assert (written["succeeded"], written["failed"]) == (1, 1)
    assert written["items"][1]["error"] == "head changed after review"
    with pytest.raises(ValueError, match="duplicate"):
        manager.pull_request_batch_status([bindings[0], bindings[0]])


def test_review_thread_and_file_viewed_writes_are_head_bound_and_confirmed(
    monkeypatch, tmp_path
):
    repo = _repository(tmp_path)
    manager = WorktreeManager(
        tmp_path / "managed", tmp_path / "worktrees.sqlite",
        allowed_project_roots=[repo],
    )
    created = manager.create(
        owner_type="task", owner_id="review-state", execution_id="review-state",
        project_path=repo,
    )
    target = Path(created["worktree_path"])
    status = WorktreeManager._public_pull_request(
        _pull_request_payload(created["branch"]), "openai/codex",
        created["branch"], [],
    ) | {"head_remote": None, "head_remote_bound": True}
    monkeypatch.setattr(
        manager, "_github_context",
        lambda *_args, **_kwargs: (created, target, "gh-test", "openai/codex"),
    )
    monkeypatch.setattr(
        manager, "_pull_request_status_from_context", lambda **_kwargs: status,
    )
    monkeypatch.setattr(
        manager, "_bind_pull_request_head_remote",
        lambda pull_request, **_kwargs: pull_request,
    )
    review_states = iter([
        {"review_threads": [WorktreeManager._public_review_thread(
            _review_details_payload()["data"]["repository"]["pullRequest"]
            ["reviewThreads"]["nodes"][0]
        )], "files": [], "stack": None},
        {"review_threads": [WorktreeManager._public_review_thread(
            _review_details_payload(resolved=True)["data"]["repository"]["pullRequest"]
            ["reviewThreads"]["nodes"][0]
        )], "files": [], "stack": None},
    ])
    thread_mutations = []
    monkeypatch.setattr(
        manager, "_pull_request_review_details", lambda **_kwargs: next(review_states),
    )
    monkeypatch.setattr(
        manager, "_mutate_review_thread",
        lambda **kwargs: thread_mutations.append(kwargs),
    )

    thread_result = manager.update_pull_request_review_thread(
        created["worktree_id"], expected_head_oid="a" * 40,
        thread_id="PRRT_thread123", resolved=True,
    )

    assert thread_result["resolved"] is True
    assert thread_mutations[0]["thread_id"] == "PRRT_thread123"

    file_states = iter([
        {"review_threads": [], "files": [WorktreeManager._public_pull_request_file(
            _review_details_payload()["data"]["repository"]["pullRequest"]
            ["files"]["nodes"][0]
        )], "stack": None},
        {"review_threads": [], "files": [WorktreeManager._public_pull_request_file(
            _review_details_payload(viewed=True)["data"]["repository"]["pullRequest"]
            ["files"]["nodes"][0]
        )], "stack": None},
    ])
    file_mutations = []
    monkeypatch.setattr(
        manager, "_pull_request_review_details", lambda **_kwargs: next(file_states),
    )
    monkeypatch.setattr(
        manager, "_mutate_file_viewed", lambda **kwargs: file_mutations.append(kwargs),
    )

    file_result = manager.update_pull_request_file_viewed(
        created["worktree_id"], expected_head_oid="a" * 40,
        path="src/demo.py", viewed=True,
    )

    assert file_result["viewed"] is True
    assert file_mutations[0]["path"] == "src/demo.py"
    file_audit = manager.actions(created["worktree_id"])[1]
    assert "src/demo.py" not in str(file_audit)
    assert len(file_audit["arguments"]["path_sha256"]) == 64


def test_review_details_paginate_threads_without_reloading_completed_files(
    monkeypatch, tmp_path
):
    manager = WorktreeManager(
        tmp_path / "managed", tmp_path / "worktrees.sqlite",
        allowed_project_roots=[tmp_path],
    )
    first = _review_details_payload()
    first_pr = first["data"]["repository"]["pullRequest"]
    first_pr["reviewThreads"]["pageInfo"] = {
        "hasNextPage": True, "endCursor": "thread-cursor-1",
    }
    second = _review_details_payload()
    second_pr = second["data"]["repository"]["pullRequest"]
    second_pr["reviewThreads"]["nodes"][0]["id"] = "PRRT_thread456"
    second_pr["reviewThreads"]["nodes"][0]["comments"]["nodes"][0]["id"] = (
        "PRRC_comment456"
    )
    payloads = iter((first, second))
    calls = []

    def graphql(_target, _gh, _query, variables, **_kwargs):
        calls.append(variables)
        return next(payloads)

    monkeypatch.setattr(manager, "_graphql", graphql)

    result = manager._pull_request_review_details(
        target=tmp_path, gh="gh-test", repository="openai/codex", number=123
    )

    assert [item["id"] for item in result["review_threads"]] == [
        "PRRT_thread123", "PRRT_thread456",
    ]
    assert len(result["files"]) == 1
    assert any("threadsAfter=thread-cursor-1" in value for value in calls[1])
    assert "fileFirst=1" in calls[1]


def test_review_and_file_graphql_mutations_require_matching_receipts(monkeypatch, tmp_path):
    manager = WorktreeManager(
        tmp_path / "managed", tmp_path / "worktrees.sqlite",
        allowed_project_roots=[tmp_path],
    )
    queries = []

    def graphql(_target, _gh, query, _variables, **_kwargs):
        queries.append(query)
        if "resolveReviewThread" in query:
            return {"data": {"resolveReviewThread": {"thread": {
                "id": "PRRT_thread123", "isResolved": True,
            }}}}
        return {"data": {"markFileAsViewed": {"pullRequest": {
            "id": "PR_kwDOTest123",
        }}}}

    monkeypatch.setattr(manager, "_graphql", graphql)

    manager._mutate_review_thread(
        target=tmp_path, gh="gh-test", thread_id="PRRT_thread123", resolved=True
    )
    manager._mutate_file_viewed(
        target=tmp_path, gh="gh-test", pull_request_id="PR_kwDOTest123",
        path="src/demo.py", viewed=True,
    )

    assert "threadId:$id" in queries[0]
    assert "pullRequestId:$id,path:$path" in queries[1]


def test_native_stack_plan_and_refresh_stop_dependents_after_failure(monkeypatch, tmp_path):
    manager = WorktreeManager(
        tmp_path / "managed", tmp_path / "worktrees.sqlite",
        allowed_project_roots=[tmp_path],
    )
    ids = [f"worktree_{value * 32}" for value in ("1", "2", "3")]
    entries = [{
        "id": f"STACK_ENTRY_{position}", "position": position,
        "number": 100 + position, "url": f"https://github.com/openai/codex/pull/{100 + position}",
        "title": f"Layer {position}", "state": "OPEN",
        "head": f"stack-{position}", "head_oid": str(position) * 40,
        "base": "main", "head_repository": "openai/codex",
    } for position in range(1, 4)]
    stack = {
        "id": "PRSTACK_native", "number": 9, "base": "main", "size": 3,
        "current_position": 1, "repository": "openai/codex", "entries": entries,
    }
    statuses = {
        worktree_id: {
            "repository": "openai/codex", "number": 101 + index,
            "title": f"Layer {index + 1}", "state": "OPEN",
            "head": f"stack-{index + 1}", "head_oid": str(index + 1) * 40,
            "base": "main", "cross_repository": False,
            "head_repository": "openai/codex",
            "head_remote_bound": True, "merge_queue": None, "stack": stack,
        }
        for index, worktree_id in enumerate(ids)
    }
    monkeypatch.setattr(
        manager, "_github_context",
        lambda worktree_id, _remote: (
            {"worktree_id": worktree_id}, tmp_path, "gh-test", "openai/codex"
        ),
    )
    monkeypatch.setattr(
        manager, "_pull_request_status_from_context",
        lambda **kwargs: statuses[kwargs["record"]["worktree_id"]],
    )
    monkeypatch.setattr(
        manager, "_bind_pull_request_head_remote",
        lambda pull_request, **_kwargs: pull_request,
    )
    monkeypatch.setattr(manager, "_pull_request_native_stack", lambda **_kwargs: stack)
    monkeypatch.setattr(manager, "_merge_queue_entry", lambda **_kwargs: None)
    calls = []

    def update(worktree_id, **kwargs):
        calls.append(worktree_id)
        if worktree_id == ids[1]:
            raise WorktreeError("layer two conflict")
        return {"number": statuses[worktree_id]["number"], "changed": True}

    monkeypatch.setattr(manager, "update_pull_request_branch", update)
    items = [{
        "worktree_id": worktree_id, "expected_head_oid": str(index + 1) * 40,
    } for index, worktree_id in enumerate(ids)]

    plan = manager.pull_request_stack_plan(items)
    result = manager.refresh_pull_request_stack(items, method="merge")

    assert [item["position"] for item in plan["entries"]] == [1, 2, 3]
    assert calls == ids[:2]
    assert [item["status"] for item in result["items"]] == [
        "succeeded", "failed", "blocked",
    ]
    assert result["items"][2]["blocked_by_position"] == 2


def test_native_stack_projection_validates_and_orders_github_entries():
    raw = {
        "id": "PRSTACK_native", "number": 9, "baseRefName": "main", "size": 2,
        "entries": {
            "nodes": [{
                "id": f"STACK_ENTRY_{position}", "position": position,
                "pullRequest": {
                    "id": f"PR_{position}", "number": 100 + position,
                    "url": f"https://github.com/openai/codex/pull/{100 + position}",
                    "title": f"Layer {position}", "state": "OPEN",
                    "headRefName": f"stack-{position}",
                    "headRefOid": str(position) * 40, "baseRefName": "main",
                    "headRepository": {"nameWithOwner": "openai/codex"},
                },
            } for position in (2, 1)],
            "pageInfo": {"hasNextPage": False, "endCursor": None},
        },
    }

    result = WorktreeManager._public_pull_request_stack(
        raw, {"id": "STACK_ENTRY_2", "position": 2}, "openai/codex"
    )

    assert result is not None
    assert result["current_position"] == 2
    assert [item["position"] for item in result["entries"]] == [1, 2]


def test_merge_group_status_uses_associated_actions_runs_and_failed_jobs(
    monkeypatch, tmp_path
):
    manager = WorktreeManager(
        tmp_path / "managed", tmp_path / "worktrees.sqlite",
        allowed_project_roots=[tmp_path],
    )
    group_oid = "b" * 40

    def raw_run(run_id, name, conclusion):
        return {
            "id": run_id, "workflow_id": run_id + 100, "name": name,
            "run_attempt": 2, "event": "merge_group", "status": "completed",
            "conclusion": conclusion, "head_sha": group_oid,
            "head_branch": "gh-readonly-queue/main/pr-123-deadbeef",
            "created_at": "2026-08-12T08:01:00Z",
            "updated_at": "2026-08-12T08:02:00Z",
            "html_url": f"https://github.com/openai/codex/actions/runs/{run_id}",
            "pull_requests": [{"number": 123}],
            "repository": {"full_name": "openai/codex"},
        }

    calls = []

    def command(_target, arguments, *, stdin=None):
        calls.append(arguments)
        if arguments[-1] == "per_page=100" and "/jobs" in arguments[4]:
            return __import__("json").dumps({
                "total_count": 1,
                "jobs": [{
                    "id": 901, "run_id": 701, "name": "pytest",
                    "head_sha": group_oid, "status": "completed",
                    "conclusion": "failure",
                    "html_url": "https://github.com/openai/codex/actions/runs/701/job/901",
                }],
            })
        return __import__("json").dumps({
            "total_count": 2,
            "workflow_runs": [raw_run(701, "CI", "failure"), raw_run(702, "Lint", "success")],
        })

    monkeypatch.setattr(manager, "_command", command)
    result = manager._merge_group_actions_status(
        target=tmp_path, gh="gh-test", repository="openai/codex", number=123,
        merge_queue={
            "enqueued_at": "2026-08-12T08:00:00Z", "head_oid": "a" * 40,
        },
    )

    assert result["state"] == "FAILED"
    assert result["head_oid"] == group_oid
    assert result["runs"][0]["failed_jobs"][0]["name"] == "pytest"
    assert result["runs"][0]["retryable"] is True
    assert any("event=merge_group" in argument for argument in calls[0])
    assert any("created=>=2026-08-12T08:00:00Z" in argument for argument in calls[0])


def test_merge_group_failed_job_retry_locks_head_group_run_and_attempt(
    monkeypatch, tmp_path
):
    repo = _repository(tmp_path)
    manager = WorktreeManager(
        tmp_path / "managed", tmp_path / "worktrees.sqlite",
        allowed_project_roots=[repo],
    )
    created = manager.create(
        owner_type="task", owner_id="merge-group", execution_id="merge-group-retry",
        project_path=repo,
    )
    status = WorktreeManager._public_pull_request(
        _pull_request_payload(created["branch"]), "openai/codex", created["branch"], [],
    ) | {"head_remote": None, "head_remote_bound": True}
    queue = {
        "state": "AWAITING_CHECKS", "position": 1,
        "enqueued_at": "2026-08-12T08:00:00Z", "estimated_seconds": 30,
        "head_oid": "a" * 40, "jump": False, "solo": False,
    }
    group_oid = "b" * 40
    group = {
        "state": "FAILED", "head_oid": group_oid,
        "runs": [{
            "id": 701, "run_attempt": 2, "status": "completed",
            "conclusion": "failure",
        }],
    }
    monkeypatch.setattr(
        manager, "_github_context",
        lambda *_args: (created, Path(created["worktree_path"]), "gh-test", "openai/codex"),
    )
    monkeypatch.setattr(manager, "_pull_request_status_from_context", lambda **_kwargs: status)
    monkeypatch.setattr(manager, "_bind_pull_request_head_remote", lambda value, **_kwargs: value)
    monkeypatch.setattr(manager, "_merge_queue_entry", lambda **_kwargs: queue)
    monkeypatch.setattr(manager, "_merge_group_actions_status", lambda **_kwargs: group)
    monkeypatch.setattr(manager, "_workflow_run", lambda **_kwargs: {
        "event": "merge_group", "head_sha": group_oid,
        "pull_request_numbers": [123], "run_attempt": 2,
        "status": "queued", "conclusion": None,
    })
    commands = []
    monkeypatch.setattr(
        manager, "_command",
        lambda _target, arguments, *, stdin=None: commands.append(arguments) or "",
    )

    result = manager.retry_pull_request_merge_group_failed_jobs(
        created["worktree_id"], expected_head_oid="a" * 40,
        expected_merge_group_oid=group_oid, workflow_run_id=701,
        expected_run_attempt=2,
    )

    assert result["accepted"] is True
    assert result["workflow_run_id"] == 701
    assert commands[0][-1].endswith("/701/rerun-failed-jobs")
    audit = manager.actions(created["worktree_id"])[0]
    assert audit["status"] == "succeeded"
    assert audit["arguments"]["expected_merge_group_oid"] == group_oid

    group["head_oid"] = "c" * 40
    with pytest.raises(WorktreeError, match="Merge group changed"):
        manager.retry_pull_request_merge_group_failed_jobs(
            created["worktree_id"], expected_head_oid="a" * 40,
            expected_merge_group_oid=group_oid, workflow_run_id=701,
            expected_run_attempt=2,
        )
    assert len(commands) == 1


@pytest.mark.parametrize(
    ("changes", "expected", "message"),
    [
        ({"draft": True}, "a" * 40, "Draft"),
        ({"review_decision": "CHANGES_REQUESTED"}, "a" * 40, "reviews"),
        ({"review_decision": "REVIEW_REQUIRED"}, "a" * 40, "reviews"),
        ({}, "b" * 40, "head changed"),
    ],
)
def test_merge_queue_rejects_unreviewed_or_changed_head(changes, expected, message):
    pull_request = {
        "state": "OPEN", "draft": False, "head_oid": "a" * 40,
        "review_decision": "APPROVED", "cross_repository": False,
        "head_remote_bound": True, **changes,
    }

    with pytest.raises(WorktreeError, match=message):
        WorktreeManager._validate_queue(pull_request, expected)


def test_pull_request_collaboration_rejects_conflicting_or_invalid_values(tmp_path):
    manager = WorktreeManager(
        tmp_path / "managed", tmp_path / "worktrees.sqlite",
        allowed_project_roots=[tmp_path],
    )
    with pytest.raises(ValueError, match="reviewer cannot"):
        manager.update_pull_request_collaboration(
            "missing", expected_head_oid="a" * 40,
            add_reviewers=["Alice"], remove_reviewers=["alice"],
        )
    with pytest.raises(ValueError, match="Invalid GitHub reviewer"):
        manager.update_pull_request_collaboration(
            "missing", expected_head_oid="a" * 40, add_reviewers=["bad reviewer"],
        )
    with pytest.raises(ValueError, match="milestone cannot"):
        manager.update_pull_request_collaboration(
            "missing", expected_head_oid="a" * 40,
            milestone="v1", clear_milestone=True,
        )


def test_pull_request_merge_rechecks_head_and_audits_rejection(monkeypatch, tmp_path):
    repo = _repository(tmp_path)
    _git(repo, "remote", "add", "origin", "https://github.com/openai/codex.git")
    manager = WorktreeManager(tmp_path / "managed", tmp_path / "worktrees.sqlite",
                              allowed_project_roots=[repo])
    created = manager.create(owner_type="task", owner_id="review", execution_id="review-3",
                             project_path=repo)
    original = WorktreeManager._command
    views = iter(["a" * 40, "b" * 40])

    def command(cwd, arguments, *, stdin=None):
        if arguments[0] == "gh-test":
            if arguments[1] == "api":
                return "[]"
            assert arguments[1:3] == ["pr", "view"]
            return __import__("json").dumps(
                _pull_request_payload(created["branch"], head=next(views))
            )
        return original(cwd, arguments, stdin=stdin)

    monkeypatch.setattr("core.worktrees.shutil.which", lambda _name: "gh-test")
    monkeypatch.setattr(WorktreeManager, "_command", staticmethod(command))

    with pytest.raises(WorktreeError, match="head changed"):
        manager.merge_pull_request(created["worktree_id"], expected_head_oid="a" * 40)

    audit = manager.actions(created["worktree_id"])[0]
    assert audit["kind"] == "pull_request_merge"
    assert audit["status"] == "failed"


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"draft": True}, "Draft"),
        ({"review_decision": "CHANGES_REQUESTED"}, "reviews"),
        ({"merge_state": "BLOCKED"}, "clean merge state"),
        ({"checks_passed": False}, "checks"),
    ],
)
def test_pull_request_safe_merge_rejects_unready_remote_state(changes, message):
    pull_request = {
        "state": "OPEN", "draft": False, "head_oid": "a" * 40,
        "review_decision": "APPROVED", "merge_state": "CLEAN",
        "checks_passed": True,
        **changes,
    }

    with pytest.raises(WorktreeError, match=message):
        WorktreeManager._validate_merge(pull_request, "a" * 40)

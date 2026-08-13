from pathlib import Path

import pytest

from core.project_guidance import ProjectGuidanceLoader
from core.project_guidance_editor import GuidanceConflictError, ProjectGuidanceEditor


def test_guidance_editor_requires_preview_and_prevents_lost_updates(tmp_path: Path):
    editor = ProjectGuidanceEditor(
        ProjectGuidanceLoader(global_directory=tmp_path / "global")
    )
    target = editor.target(tmp_path, tmp_path, "AGENTS.md")
    preview = editor.preview(target, "first rule", None, "thread-1")

    with pytest.raises(GuidanceConflictError, match="reviewed"):
        editor.apply(target, "different rule", None, "thread-1", preview["preview_token"])

    created = editor.apply(
        target, "first rule", None, "thread-1", preview["preview_token"]
    )
    assert target.read_text(encoding="utf-8") == "first rule\n"

    second = editor.preview(
        target, "second rule", created["after_sha256"], "thread-1"
    )
    target.write_text("external change\n", encoding="utf-8")
    with pytest.raises(GuidanceConflictError, match="changed"):
        editor.apply(
            target,
            "second rule",
            created["after_sha256"],
            "thread-1",
            second["preview_token"],
        )
    assert target.read_text(encoding="utf-8") == "external change\n"


def test_guidance_editor_rejects_invalid_targets(tmp_path: Path):
    editor = ProjectGuidanceEditor(ProjectGuidanceLoader())
    with pytest.raises(ValueError, match="Only AGENTS"):
        editor.target(tmp_path, tmp_path, "README.md")
    with pytest.raises(ValueError, match="escapes"):
        editor.target(tmp_path, tmp_path.parent, "AGENTS.md")

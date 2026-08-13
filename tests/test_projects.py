import pytest

from core.project_guidance import ProjectGuidanceLoader
from core.projects import ProjectCatalog


def test_project_catalog_discovers_projects_and_hides_generated_content(tmp_path):
    project = tmp_path / "demo"
    project.mkdir()
    (project / "pyproject.toml").write_text("[project]", encoding="utf-8")
    (project / "main.py").write_text("print('ok')", encoding="utf-8")
    (project / ".env").write_text("SECRET=x", encoding="utf-8")
    (project / "node_modules").mkdir()
    catalog = ProjectCatalog([tmp_path], project)

    projects = catalog.projects()
    tree = catalog.tree(str(project))

    assert projects[0]["name"] == "demo"
    assert projects[0]["kind"] == "Python"
    assert {item["name"] for item in tree["entries"]} == {
        "main.py",
        "pyproject.toml",
    }


def test_project_context_is_normalized_and_cannot_escape(tmp_path):
    project = tmp_path / "demo"
    source = project / "src"
    source.mkdir(parents=True)
    (source / "app.py").write_text("", encoding="utf-8")
    catalog = ProjectCatalog([tmp_path], project)

    context = catalog.normalize_context(
        {
            "project_path": str(project),
            "relative_path": "src",
            "selected_files": ["src/app.py"],
        }
    )

    assert context["project_name"] == "demo"
    assert context["relative_path"] == "src"
    assert context["selected_files"] == ["src/app.py"]
    worktree_context = catalog.normalize_context(
        {
            "project_path": str(project),
            "source_project_path": str(project),
            "worktree_id": "worktree-1",
        }
    )
    assert worktree_context["source_project_path"] == str(project.resolve())
    assert worktree_context["worktree_id"] == "worktree-1"
    with pytest.raises(ValueError, match="escapes"):
        catalog.normalize_context(
            {
                "project_path": str(project),
                "selected_files": ["../outside.py"],
            }
        )


def test_project_guidance_loads_global_root_and_nearest_override(tmp_path):
    global_dir = tmp_path / "global"
    project = tmp_path / "demo"
    nested = project / "src" / "feature"
    global_dir.mkdir()
    nested.mkdir(parents=True)
    (global_dir / "AGENTS.md").write_text("global rule", encoding="utf-8")
    (project / "AGENTS.md").write_text("root rule", encoding="utf-8")
    (project / "src" / "AGENTS.md").write_text("ignored rule", encoding="utf-8")
    (project / "src" / "AGENTS.override.md").write_text(
        "src override", encoding="utf-8"
    )
    (nested / "AGENTS.md").write_text("nearest rule", encoding="utf-8")

    documents = ProjectGuidanceLoader(global_directory=global_dir).load(project, nested)

    assert [item.content for item in documents] == [
        "global rule",
        "root rule",
        "src override",
        "nearest rule",
    ]
    assert documents[-1].path.endswith("src\\feature\\AGENTS.md")


def test_project_guidance_is_bounded_and_rejects_directory_escape(tmp_path):
    project = tmp_path / "demo"
    project.mkdir()
    (project / "AGENTS.md").write_text("1234567890", encoding="utf-8")
    loader = ProjectGuidanceLoader(
        global_directory=tmp_path / "missing",
        max_file_bytes=8,
        max_total_bytes=5,
    )

    documents = loader.load(project, project)

    assert documents[0].content == "12345"
    assert documents[0].truncated is True
    with pytest.raises(ValueError, match="escapes"):
        loader.load(project, tmp_path)

import pytest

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
    with pytest.raises(ValueError, match="escapes"):
        catalog.normalize_context(
            {
                "project_path": str(project),
                "selected_files": ["../outside.py"],
            }
        )

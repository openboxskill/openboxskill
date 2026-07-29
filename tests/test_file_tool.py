from tools.file_tool import FileTool


def test_list_files_skips_generated_content_by_default(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("print('ok')", encoding="utf-8")
    (tmp_path / "loose.pyc").write_bytes(b"compiled")
    for directory in (
        "__pycache__",
        ".mempalace-venv",
        ".pytest_cache",
        "build-temp",
        "dist",
        "node_modules",
        "release",
    ):
        target = tmp_path / directory
        target.mkdir()
        (target / "generated.bin").write_bytes(b"generated")

    tool = FileTool(tmp_path)
    listed = tool.list_files()

    assert listed == [str((tmp_path / "src" / "app.py").resolve())]


def test_list_files_can_include_generated_content_explicitly(tmp_path):
    (tmp_path / "release").mkdir()
    artifact = tmp_path / "release" / "app.exe"
    artifact.write_bytes(b"binary")

    listed = FileTool(tmp_path).list_files(include_generated=True)

    assert str(artifact.resolve()) in listed

import base64
import json
import os
import subprocess
import sys
from pathlib import Path

from attachments.store import AttachmentStore


def test_attachment_module_keeps_heavy_parsers_lazy():
    root = Path(__file__).resolve().parents[1]
    script = (
        "import json, os, sys; "
        "import attachments.store; "
        "print(json.dumps({"
        "'openblas': os.environ.get('OPENBLAS_NUM_THREADS'), "
        "'loaded': sorted(name for name in "
        "('openpyxl', 'numpy', 'docx', 'pptx', 'pypdf') if name in sys.modules)"
        "}))"
    )
    environment = os.environ.copy()
    environment.pop("OPENBLAS_NUM_THREADS", None)

    completed = subprocess.run(
        [sys.executable, "-c", script],
        cwd=root,
        env=environment,
        capture_output=True,
        text=True,
        check=True,
    )

    assert json.loads(completed.stdout) == {"openblas": "1", "loaded": []}


def test_attachment_module_preserves_explicit_openblas_limit():
    root = Path(__file__).resolve().parents[1]
    environment = {**os.environ, "OPENBLAS_NUM_THREADS": "3"}

    completed = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import os; import attachments.store; "
                "print(os.environ['OPENBLAS_NUM_THREADS'])"
            ),
        ],
        cwd=root,
        env=environment,
        capture_output=True,
        text=True,
        check=True,
    )

    assert completed.stdout.strip() == "3"


def test_attachment_store_extracts_text_document(tmp_path):
    store = AttachmentStore(tmp_path / "uploads")
    saved = store.save(
        "notes.md",
        "text/markdown",
        base64.b64encode("关键结论：附件可用".encode()).decode(),
    )

    prepared = store.prepare([saved["id"]])

    assert "关键结论：附件可用" in prepared["text"]
    assert prepared["names"] == ["notes.md"]
    assert prepared["images"] == []


def test_attachment_store_builds_model_image_data_url(tmp_path):
    store = AttachmentStore(tmp_path / "uploads")
    saved = store.save(
        "screen.png",
        "image/png",
        base64.b64encode(b"\x89PNG\r\n\x1a\nfake").decode(),
    )

    prepared = store.prepare([saved["id"]])

    assert prepared["images"][0]["url"].startswith("data:image/png;base64,")


def test_attachment_store_extracts_spreadsheet_on_demand(tmp_path):
    from openpyxl import Workbook

    source = tmp_path / "source.xlsx"
    workbook = Workbook()
    workbook.active.append(["项目", "状态"])
    workbook.active.append(["Bigbox", "已优化"])
    workbook.save(source)
    store = AttachmentStore(tmp_path / "uploads")
    saved = store.save_path(
        "report.xlsx",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        source,
    )

    prepared = store.prepare([saved["id"]])

    assert "项目\t状态" in prepared["text"]
    assert "Bigbox\t已优化" in prepared["text"]


def test_attachment_store_blocks_unsupported_and_oversized_files(tmp_path):
    store = AttachmentStore(tmp_path / "uploads", max_file_bytes=4)

    for filename, content in (("malware.exe", b"x"), ("large.txt", b"12345")):
        try:
            store.save(
                filename,
                "application/octet-stream",
                base64.b64encode(content).decode(),
            )
        except ValueError:
            pass
        else:
            raise AssertionError(f"{filename} should be blocked")

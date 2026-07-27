"""Security and retention tests for opaque long-tool-output references."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest

from core.tool_output_store import ToolOutputStore


def test_save_redacts_secrets_and_reads_token_pages(tmp_path):
    store = ToolOutputStore(tmp_path / "outputs")
    secret = "sk-" + ("a" * 30)
    content = f"begin {secret} " + ("中间内容 " * 100) + "end"

    reference = store.save("run-1", "../../unsafe tool", content)
    first = store.read(reference["reference_id"], 0, 20)
    second = store.read(reference["reference_id"], 20, 20)
    persisted = "\n".join(
        path.read_text(encoding="utf-8")
        for path in (tmp_path / "outputs").rglob("*.txt")
    )

    assert reference["reference_id"].startswith("toolout_")
    assert secret not in persisted
    assert "[REDACTED]" in persisted
    assert first != second
    assert reference["reference_id"] in first
    assert not (tmp_path / "unsafe tool").exists()


@pytest.mark.parametrize(
    "reference",
    [
        "../index.json",
        "toolout_../../secret",
        "toolout_not-a-uuid",
        "C:\\Windows\\win.ini",
    ],
)
def test_read_rejects_non_opaque_references(tmp_path, reference):
    store = ToolOutputStore(tmp_path / "outputs")

    with pytest.raises(ValueError, match="Invalid tool output reference"):
        store.read(reference)


def test_index_path_escape_is_rejected_even_for_valid_reference(tmp_path):
    store = ToolOutputStore(tmp_path / "outputs")
    reference = store.save("run", "tool", "safe")
    index = json.loads(store.index_path.read_text(encoding="utf-8"))
    index[reference["reference_id"]]["relative_path"] = "../../outside.txt"
    store.index_path.write_text(json.dumps(index), encoding="utf-8")

    with pytest.raises(ValueError, match="escapes"):
        store.read(reference["reference_id"])


def test_store_enforces_single_file_and_total_limits(tmp_path):
    store = ToolOutputStore(
        tmp_path / "outputs",
        single_file_max_bytes=10,
        total_max_bytes=15,
    )
    store.save("run", "one", "1234567890")

    with pytest.raises(ValueError, match="single-file"):
        store.save("run", "large", "x" * 11)
    with pytest.raises(ValueError, match="total"):
        store.save("run", "two", "123456")


def test_prune_removes_only_expired_outputs(tmp_path):
    store = ToolOutputStore(tmp_path / "outputs")
    old = store.save("run-old", "tool", "old")
    fresh = store.save("run-new", "tool", "fresh")
    index = json.loads(store.index_path.read_text(encoding="utf-8"))
    index[old["reference_id"]]["created_at"] = (
        datetime.now(UTC) - timedelta(days=10)
    ).isoformat()
    store.index_path.write_text(json.dumps(index), encoding="utf-8")

    assert store.prune(7) == 1
    with pytest.raises(KeyError):
        store.read(old["reference_id"])
    assert "fresh" in store.read(fresh["reference_id"])

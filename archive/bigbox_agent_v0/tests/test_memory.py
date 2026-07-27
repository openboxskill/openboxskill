import json

import pytest

from bigbox_agent import FileMemory, Message


def test_file_memory_round_trip(tmp_path):
    memory = FileMemory(tmp_path)
    memory.append("assistant", Message("user", "你好"))
    memory.append("assistant", Message("assistant", "你好！"))

    assert [item.content for item in memory.load("assistant")] == ["你好", "你好！"]
    raw = (tmp_path / "assistant.jsonl").read_text(encoding="utf-8")
    assert json.loads(raw.splitlines()[0])["content"] == "你好"


def test_file_memory_rejects_path_traversal(tmp_path):
    memory = FileMemory(tmp_path)
    with pytest.raises(ValueError):
        memory.load("../secret")


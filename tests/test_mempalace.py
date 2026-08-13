import json
import subprocess
import sys
from pathlib import Path
from threading import Event
from types import ModuleType, SimpleNamespace

from config.settings import Settings
from memory.mempalace import (
    MemPalaceMemory,
    _is_worth_archiving,
    _subprocess_window_kwargs,
    build_memory_manager,
)


def test_mempalace_subprocesses_hide_windows_console(monkeypatch):
    monkeypatch.setattr("memory.mempalace.sys.platform", "win32")

    assert _subprocess_window_kwargs() == {
        "creationflags": subprocess.CREATE_NO_WINDOW,
    }


def test_mempalace_subprocesses_do_not_set_creation_flags_elsewhere(monkeypatch):
    monkeypatch.setattr("memory.mempalace.sys.platform", "linux")

    assert _subprocess_window_kwargs() == {}

# Reusable substantive text that passes the memory-worthiness gate (>80 chars combined).
_USER_SUBSTANTIVE = "我们决定把微信公众号自动发布系统的技术栈从 Python 迁移到 Node.js，主要原因是统一前后端语言"
_AGENT_SUBSTANTIVE = "已记录。迁移方案：采集和摘要模块保留 Python，微信 API 对接和 HTML 生成改用 Node.js，通过子进程调用衔接"


def test_auto_backend_falls_back_when_mempalace_is_unavailable(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(MemPalaceMemory, "is_available", staticmethod(lambda: False))
    manager = build_memory_manager(
        Settings(
            _env_file=None,
            memory_backend="auto",
            bigbox_memory_dir=Path("memory/data"),
        )
    )

    assert manager.backend_name == "local"


def test_auto_backend_discovers_conventional_isolated_environment(
    monkeypatch,
    tmp_path,
):
    monkeypatch.chdir(tmp_path)
    scripts = tmp_path / ".mempalace-venv" / "Scripts"
    scripts.mkdir(parents=True)
    (scripts / "python.exe").touch()
    (scripts / "mempalace.exe").touch()
    monkeypatch.setattr(MemPalaceMemory, "is_available", staticmethod(lambda: False))

    manager = build_memory_manager(
        Settings(
            _env_file=None,
            memory_backend="auto",
            bigbox_memory_dir=Path("memory/data"),
        )
    )

    assert manager.backend_name == "mempalace"
    assert manager.vector_memory.python_executable == str(
        (scripts / "python.exe").resolve()
    )
    assert manager.vector_memory.command == str(scripts / "mempalace.exe")


def test_mempalace_archives_verbatim_conversation(tmp_path):
    backend = MemPalaceMemory(
        wing="bigbox",
        inbox_dir=tmp_path,
        background_ingest=False,
    )

    backend.archive(
        _USER_SUBSTANTIVE,
        "creative_agent",
        {"result": _AGENT_SUBSTANTIVE},
    )

    transcript = next(tmp_path.glob("*.md")).read_text(encoding="utf-8")
    assert _USER_SUBSTANTIVE in transcript
    assert _AGENT_SUBSTANTIVE in transcript
    assert "creative_agent" in transcript
    assert "\n\n## User" not in transcript


def test_mempalace_search_uses_official_python_api(monkeypatch, tmp_path):
    config_module = ModuleType("mempalace.config")
    config_module.MempalaceConfig = lambda: SimpleNamespace(palace_path=tmp_path)
    searcher_module = ModuleType("mempalace.searcher")
    captured = {}

    def fake_search_memories(**kwargs):
        captured.update(kwargs)
        return {"results": [{"text": "过去的创业计划", "similarity": 0.9}]}

    searcher_module.search_memories = fake_search_memories
    monkeypatch.setitem(sys.modules, "mempalace.config", config_module)
    monkeypatch.setitem(sys.modules, "mempalace.searcher", searcher_module)
    monkeypatch.setattr(MemPalaceMemory, "is_available", staticmethod(lambda: True))

    results = MemPalaceMemory(wing="bigbox", inbox_dir=tmp_path).search(
        "创业",
        namespace="creative_agent",
    )

    assert results[0]["text"] == "过去的创业计划"
    assert captured["wing"] == "bigbox"
    assert captured["room"] is None
    assert captured["n_results"] == 5
    assert results[0]["requested_by"] == "creative_agent"


def test_project_memory_uses_separate_wing_and_searches_global_plus_project(
    monkeypatch,
    tmp_path,
):
    backend = MemPalaceMemory(
        wing="bigbox-personal",
        inbox_dir=tmp_path / "inbox",
        outbox_dir=tmp_path / "outbox",
        background_ingest=False,
    )
    backend.archive(
        _USER_SUBSTANTIVE,
        "work_agent",
        {"result": _AGENT_SUBSTANTIVE},
        metadata={"memory_id": "mem_project", "scope": "project", "project_id": "abc123"},
    )
    event = json.loads(next((tmp_path / "outbox").glob("*.json")).read_text("utf-8"))
    calls = []

    def search_wing(_query, *, wing, limit):
        calls.append((wing, limit))
        return [{"text": wing}]

    monkeypatch.setattr(backend, "_search_wing", search_wing)
    results = backend.search("约定", limit=5, namespace="project:abc123")

    assert event["wing"] == "bigbox-personal-project-abc123"
    assert event["memory_id"] == "mem_project"
    assert calls == [("bigbox-personal", 5), ("bigbox-personal-project-abc123", 5)]
    assert [item["scope"] for item in results] == ["global", "project"]
    assert results[1]["project_id"] == "abc123"


def test_outbox_is_durable_idempotent_and_reports_health(monkeypatch, tmp_path):
    backend = MemPalaceMemory(
        wing="bigbox-personal",
        inbox_dir=tmp_path / "inbox",
        outbox_dir=tmp_path / "outbox",
        background_ingest=False,
    )
    mined = []
    monkeypatch.setattr(backend, "_mine_event", lambda event: mined.append(event["id"]))

    backend.archive(
        _USER_SUBSTANTIVE,
        "work_agent",
        {"result": _AGENT_SUBSTANTIVE},
    )

    assert backend.diagnostics()["queue"]["pending"] == 1
    assert backend.drain_outbox() == {"completed": 1, "failed": 0}
    assert backend.drain_outbox() == {"completed": 0, "failed": 0}
    assert len(mined) == 1
    assert backend.diagnostics()["queue"]["completed"] == 1


def test_failed_outbox_event_can_be_retried(monkeypatch, tmp_path):
    backend = MemPalaceMemory(
        wing="bigbox-personal",
        inbox_dir=tmp_path / "inbox",
        outbox_dir=tmp_path / "outbox",
        background_ingest=False,
    )
    backend.archive(
        _USER_SUBSTANTIVE,
        "knowledge_agent",
        {"result": _AGENT_SUBSTANTIVE},
    )
    monkeypatch.setattr(
        backend,
        "_mine_event",
        lambda event: (_ for _ in ()).throw(RuntimeError("offline")),
    )

    assert backend.drain_outbox() == {"completed": 0, "failed": 1}
    assert backend.diagnostics()["queue"]["failed"] == 1

    monkeypatch.setattr(backend, "_mine_event", lambda event: None)
    assert backend.drain_outbox() == {"completed": 1, "failed": 0}
    event = json.loads(next((tmp_path / "outbox").glob("*.json")).read_text("utf-8"))
    assert event["status"] == "completed"
    assert event["attempts"] == 2


def test_transcript_and_outbox_redact_secrets_before_disk(tmp_path):
    backend = MemPalaceMemory(
        wing="bigbox-personal",
        inbox_dir=tmp_path / "inbox",
        outbox_dir=tmp_path / "outbox",
        background_ingest=False,
    )
    secret = "github_pat_" + "abcdefghijklmnopqrstuvwxyz123456"
    backend.archive(
        f"请长期记录这项架构决定，api_key={secret} 只用于迁移期，完成后必须轮换并撤销旧凭据。",
        "work_agent",
        {
            "result": (
                f"架构决定已形成：Bearer {secret} 不进入记忆侧车，"
                "迁移完成后执行轮换、撤销和审计。"
            )
        },
    )

    persisted = "\n".join(
        path.read_text(encoding="utf-8")
        for path in tmp_path.rglob("*")
        if path.is_file()
    )
    assert secret not in persisted
    assert "[REDACTED]" in persisted


def test_start_recovers_interrupted_outbox_event(monkeypatch, tmp_path):
    backend = MemPalaceMemory(
        wing="bigbox-personal",
        inbox_dir=tmp_path / "inbox",
        outbox_dir=tmp_path / "outbox",
        background_ingest=False,
    )
    backend.archive(
        _USER_SUBSTANTIVE,
        "work_agent",
        {"result": _AGENT_SUBSTANTIVE},
    )
    event_path = next((tmp_path / "outbox").glob("*.json"))
    event = json.loads(event_path.read_text("utf-8"))
    event["status"] = "processing"
    event_path.write_text(json.dumps(event), encoding="utf-8")
    monkeypatch.setattr(backend, "_mine_event", lambda event: None)

    backend.background_ingest = True
    backend.start()

    assert backend.shutdown(timeout=2.0) is True
    recovered = json.loads(event_path.read_text("utf-8"))
    assert recovered["status"] == "completed"
    assert recovered["attempts"] == 1


def test_shutdown_is_bounded_and_reports_worker_state(monkeypatch, tmp_path):
    backend = MemPalaceMemory(
        wing="bigbox-personal",
        inbox_dir=tmp_path / "inbox",
        outbox_dir=tmp_path / "outbox",
        background_ingest=False,
    )
    backend.archive(
        _USER_SUBSTANTIVE,
        "work_agent",
        {"result": _AGENT_SUBSTANTIVE},
    )
    started = Event()
    release = Event()

    def slow_mine(event):
        started.set()
        release.wait(timeout=2.0)

    monkeypatch.setattr(backend, "_mine_event", slow_mine)
    backend.background_ingest = True
    backend.start()
    assert started.wait(timeout=1.0)

    assert backend.diagnostics()["worker"]["running"] is True
    assert backend.shutdown(timeout=0.01) is False
    assert backend.diagnostics()["worker"]["closing"] is True

    release.set()
    assert backend.shutdown(timeout=2.0) is True


def test_wake_up_uses_memory_stack_and_is_cached(monkeypatch, tmp_path):
    layers_module = ModuleType("mempalace.layers")
    calls = []

    class FakeStack:
        def __init__(self, palace_path=None):
            calls.append(("init", palace_path))

        def wake_up(self, wing=None):
            calls.append(("wake_up", wing))
            return "L0 identity\nL1 essential story"

    layers_module.MemoryStack = FakeStack
    monkeypatch.setitem(sys.modules, "mempalace.layers", layers_module)
    monkeypatch.setattr(MemPalaceMemory, "is_available", staticmethod(lambda: True))
    backend = MemPalaceMemory(
        wing="bigbox-personal",
        inbox_dir=tmp_path,
        background_ingest=False,
    )

    assert backend.wake_up() == "L0 identity\nL1 essential story"
    assert backend.wake_up() == "L0 identity\nL1 essential story"
    assert calls.count(("wake_up", "bigbox-personal")) == 1


# ---------------------------------------------------------------------------
# Memory-worthiness filter tests
# ---------------------------------------------------------------------------

class TestIsWorthArchiving:
    """Verify the rule-based gate that decides what gets remembered."""

    def test_acknowledgments_are_dropped(self):
        for ack in ("好的", "嗯", "OK", "谢谢", "收到", "知道了", "👍", "哈哈", "我去", "666"):
            assert _is_worth_archiving(ack, "这是一段足够长的回复内容" * 10) is False, ack

    def test_ephemeral_queries_are_dropped(self):
        for q in (
            "今天合肥有什么新闻",
            "现在天气怎么样",
            "帮我查一下最新汇率",
            "今日气温多少",
        ):
            assert _is_worth_archiving(q, "合肥今天多云转晴，气温28到35度，东南风三级" * 3) is False, q

    def test_short_exchanges_are_dropped(self):
        assert _is_worth_archiving("短", "也短") is False

    def test_substantive_conversation_is_kept(self):
        assert _is_worth_archiving(_USER_SUBSTANTIVE, _AGENT_SUBSTANTIVE) is True

    def test_archive_skips_trivial_turns(self, tmp_path):
        """End-to-end: trivial turns produce no inbox files."""
        backend = MemPalaceMemory(
            wing="bigbox",
            inbox_dir=tmp_path,
            background_ingest=False,
        )
        backend.archive("好的", "manager_agent", {"response": "收到，已经帮你处理完了"})
        backend.archive("今天合肥天气怎么样", "manager_agent", {"response": "合肥今天晴，32度"})
        assert list(tmp_path.glob("*.md")) == []

    def test_archive_keeps_substantive_turns(self, tmp_path):
        """End-to-end: substantive turns do produce inbox files."""
        backend = MemPalaceMemory(
            wing="bigbox",
            inbox_dir=tmp_path,
            background_ingest=False,
        )
        backend.archive(_USER_SUBSTANTIVE, "manager_agent", {"response": _AGENT_SUBSTANTIVE})
        assert len(list(tmp_path.glob("*.md"))) == 1

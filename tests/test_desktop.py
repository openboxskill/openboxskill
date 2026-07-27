import os
import socket
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from desktop import _ensure_single_instance, find_free_port, start_server
from main import prepare_packaged_workspace


def test_ensure_single_instance_exits_when_mutex_already_exists(monkeypatch):
    kernel32 = SimpleNamespace(
        CreateMutexW=lambda *_args: 1,
        GetLastError=lambda: 183,
    )
    user32 = SimpleNamespace(
        FindWindowW=lambda *_args: 42,
        ShowWindow=lambda *_args: True,
        SetForegroundWindow=lambda *_args: True,
    )
    fake_ctypes = SimpleNamespace(
        windll=SimpleNamespace(kernel32=kernel32, user32=user32)
    )
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setitem(sys.modules, "ctypes", fake_ctypes)

    with pytest.raises(SystemExit) as exc_info:
        _ensure_single_instance()

    assert exc_info.value.code == 0


def test_find_free_port_returns_bindable_local_port():
    port = find_free_port()

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", port))


def test_desktop_server_starts_on_dynamic_port():
    port = find_free_port()
    server, thread = start_server("127.0.0.1", port)

    assert server.started is True
    assert thread.is_alive()

    server.should_exit = True
    thread.join(timeout=5)
    assert not thread.is_alive()


def test_packaged_release_switches_to_authoritative_workspace(monkeypatch, tmp_path):
    workspace = tmp_path / "Bigbox"
    release = workspace / "release" / "Bigbox-AI-Agent-v0.2.1"
    release.mkdir(parents=True)
    (workspace / "pyproject.toml").write_text("", encoding="utf-8")
    (workspace / "main.py").write_text("", encoding="utf-8")
    (workspace / "memory").mkdir()
    original_cwd = Path.cwd()
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(release / "Bigbox-AI-Agent.exe"))

    try:
        assert prepare_packaged_workspace() == workspace
        assert Path.cwd() == workspace
    finally:
        os.chdir(original_cwd)

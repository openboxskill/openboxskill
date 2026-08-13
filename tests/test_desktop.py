import os
import socket
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import desktop as desktop_module
from desktop import (
    _ensure_single_instance,
    acquire_background_instance,
    find_free_port,
    start_server,
)
from main import (
    packaged_desktop_log_path,
    prepare_packaged_workspace,
    report_packaged_startup_failure,
)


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


def test_background_instance_never_activates_desktop_window(monkeypatch):
    calls = []
    kernel32 = SimpleNamespace(
        CreateMutexW=lambda *_args: 1,
        GetLastError=lambda: 183,
    )
    user32 = SimpleNamespace(FindWindowW=lambda *_args: calls.append("window"))
    fake_ctypes = SimpleNamespace(
        windll=SimpleNamespace(kernel32=kernel32, user32=user32)
    )
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setitem(sys.modules, "ctypes", fake_ctypes)

    assert acquire_background_instance() is False
    assert calls == []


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


def test_desktop_server_allows_packaged_cold_start_longer_than_thirty_seconds(
    monkeypatch,
):
    server = SimpleNamespace(
        started=False,
        should_exit=False,
        run=lambda: None,
    )

    class FakeThread:
        def start(self):
            return None

        def is_alive(self):
            return True

    thread = FakeThread()
    clock = iter((0.0, 45.0))
    monkeypatch.setattr(
        desktop_module.uvicorn,
        "Config",
        lambda *_args, **_kwargs: object(),
    )
    monkeypatch.setattr(
        desktop_module.uvicorn,
        "Server",
        lambda _config: server,
    )
    monkeypatch.setattr(
        desktop_module.threading,
        "Thread",
        lambda **_kwargs: thread,
    )
    monkeypatch.setattr(desktop_module.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(
        desktop_module.time,
        "sleep",
        lambda _seconds: setattr(server, "started", True),
    )

    actual_server, actual_thread = start_server("127.0.0.1", 8765)

    assert actual_server is server
    assert actual_thread is thread
    assert server.should_exit is False


def test_run_desktop_reuses_process_global_application(monkeypatch):
    observed = {}
    server = SimpleNamespace(should_exit=False)
    thread = SimpleNamespace(join=lambda timeout: observed.setdefault("join", timeout))
    webview = SimpleNamespace(
        create_window=lambda title, url, **kwargs: observed.update(
            title=title,
            url=url,
            window=kwargs,
        ),
        start=lambda **kwargs: observed.update(webview_start=kwargs),
    )
    connector = SimpleNamespace(start_remote_connector=lambda *_args, **_kwargs: None)

    monkeypatch.setattr(desktop_module, "_ensure_single_instance", lambda: None)
    monkeypatch.setattr(desktop_module, "find_free_port", lambda _host: 54321)
    monkeypatch.setattr(
        desktop_module,
        "start_server",
        lambda host, port, application: (
            observed.update(host=host, port=port, application=application)
            or (server, thread)
        ),
    )
    monkeypatch.setattr(
        desktop_module.app.state,
        "local_auth_token",
        "shared-token",
        raising=False,
    )
    monkeypatch.setitem(sys.modules, "webview", webview)
    monkeypatch.setitem(sys.modules, "mobile.connector.service", connector)

    desktop_module.run_desktop()

    assert observed["application"] is desktop_module.app
    assert observed["host"] == "127.0.0.1"
    assert observed["port"] == 54321
    assert observed["url"].endswith("/?token=shared-token")
    assert observed["webview_start"] == {"private_mode": False}
    assert server.should_exit is True
    assert observed["join"] == 5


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


def test_packaged_desktop_log_uses_local_app_data(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))

    assert packaged_desktop_log_path() == (
        tmp_path / "Bigbox-AI-Agent" / "logs" / "desktop-startup.log"
    )


def test_packaged_startup_failure_is_written_to_log(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(sys, "platform", "linux")
    error = RuntimeError("desktop boom")

    path = report_packaged_startup_failure(error)

    assert path is not None
    content = path.read_text(encoding="utf-8")
    assert "Packaged desktop startup failed" in content
    assert "RuntimeError: desktop boom" in content

"""Native desktop launcher for the Bigbox Web Console."""

from __future__ import annotations

import socket
import sys
import threading
import time
from pathlib import Path

import uvicorn

from web.app import app


def _ensure_single_instance() -> None:
    if sys.platform != "win32":
        return

    import ctypes

    kernel32 = ctypes.windll.kernel32
    user32 = ctypes.windll.user32
    kernel32.CreateMutexW(None, False, "Bigbox-AI-Agent-SingleInstance")
    if kernel32.GetLastError() == 183:
        window = user32.FindWindowW(None, "Bigbox AI Agent")
        if window:
            user32.ShowWindow(window, 9)
            user32.SetForegroundWindow(window)
        sys.exit(0)


def _connector_config_path() -> Path:
    if getattr(sys, "frozen", False):
        workspace_config = Path.cwd() / "mobile" / "private" / "connector.env"
        if workspace_config.is_file():
            return workspace_config
        base = Path(sys.executable).resolve().parent
    else:
        base = Path(__file__).resolve().parent
    return base / "mobile" / "private" / "connector.env"


def find_free_port(host: str = "127.0.0.1") -> int:
    """Ask the operating system for an available local TCP port."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind((host, 0))
        return int(listener.getsockname()[1])


def start_server(host: str, port: int) -> tuple[uvicorn.Server, threading.Thread]:
    """Start the local FastAPI server in a background thread."""
    config = uvicorn.Config(
        app,
        host=host,
        port=port,
        log_level="warning",
        access_log=False,
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(
        target=server.run,
        name="bigbox-desktop-server",
        daemon=True,
    )
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started and thread.is_alive():
        if time.monotonic() >= deadline:
            server.should_exit = True
            raise RuntimeError("Bigbox local server did not start in time")
        time.sleep(0.05)
    if not thread.is_alive():
        raise RuntimeError("Bigbox local server failed to start")
    return server, thread


def run_desktop() -> None:
    """Open Bigbox as a native window without exposing its internal port."""
    _ensure_single_instance()

    import webview

    host = "127.0.0.1"
    port = find_free_port(host)
    server, thread = start_server(host, port)
    connector_service = None
    try:
        from mobile.connector.service import start_remote_connector

        connector_service = start_remote_connector(
            f"http://{host}:{port}",
            _connector_config_path(),
        )
    except Exception:  # noqa: BLE001 - remote access must not block local Bigbox
        connector_service = None
    try:
        webview.create_window(
            "Bigbox AI Agent",
            f"http://{host}:{port}",
            width=1440,
            height=900,
            min_size=(960, 640),
            text_select=True,
        )
        webview.start(private_mode=False)
    finally:
        if connector_service is not None:
            connector_thread, connector_stop = connector_service
            connector_stop.set()
            connector_thread.join(timeout=3)
        server.should_exit = True
        thread.join(timeout=5)

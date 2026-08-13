"""Native desktop launcher for the Bigbox Web Console."""

from __future__ import annotations

import logging
import socket
import sys
import threading
import time
from pathlib import Path

import uvicorn

from config.settings import get_settings
from web.app import app, create_app
from web.auth import generate_session_token

logger = logging.getLogger(__name__)
SERVER_STARTUP_TIMEOUT_SECONDS = 30.0
SERVER_SHUTDOWN_TIMEOUT_SECONDS = 5.0


def _ensure_single_instance(*, activate_window: bool = True) -> None:
    if sys.platform != "win32":
        return

    import ctypes

    kernel32 = ctypes.windll.kernel32
    user32 = ctypes.windll.user32
    kernel32.CreateMutexW(None, False, "Bigbox-AI-Agent-SingleInstance")
    if kernel32.GetLastError() == 183:
        window = user32.FindWindowW(None, "Bigbox AI Agent") if activate_window else None
        if activate_window and window:
            user32.ShowWindow(window, 9)
            user32.SetForegroundWindow(window)
        sys.exit(0)


def acquire_background_instance() -> bool:
    """Own the same Windows mutex without activating an existing desktop window."""
    if sys.platform != "win32":
        return True
    import ctypes

    kernel32 = ctypes.windll.kernel32
    kernel32.CreateMutexW(None, False, "Bigbox-AI-Agent-SingleInstance")
    return kernel32.GetLastError() != 183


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


def start_server(
    host: str,
    port: int,
    application=None,
    *,
    startup_timeout_seconds: float = SERVER_STARTUP_TIMEOUT_SECONDS,
) -> tuple[uvicorn.Server, threading.Thread]:
    """Start the local FastAPI server in a background thread."""
    config = uvicorn.Config(
        application or app,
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
    deadline = time.monotonic() + startup_timeout_seconds
    while not server.started and thread.is_alive():
        if time.monotonic() >= deadline:
            server.should_exit = True
            thread.join(timeout=SERVER_SHUTDOWN_TIMEOUT_SECONDS)
            raise RuntimeError("Bigbox local server did not start in time")
        time.sleep(0.05)
    if not thread.is_alive():
        raise RuntimeError("Bigbox local server failed to start")
    return server, thread


def run_desktop() -> None:
    """Open Bigbox as a native window without exposing its internal port."""
    logger.info("Desktop startup entered")
    _ensure_single_instance()
    logger.info("Single-instance check passed")

    import webview

    logger.info("PyWebView imported")
    host = "127.0.0.1"
    port = find_free_port(host)
    logger.info("Selected local desktop port: %s", port)
    settings = get_settings()
    auth_token = (
        generate_session_token()
        if settings.web_auth_enabled
        else None
    )
    if auth_token is None:
        logger.warning("Web authentication is disabled")
    application = create_app(settings, auth_token=auth_token)
    logger.info("FastAPI application created")
    server, thread = start_server(host, port, application)
    logger.info("Local desktop server started")
    connector_service = None
    try:
        from mobile.connector.service import start_remote_connector

        connector_service = start_remote_connector(
            f"http://{host}:{port}",
            _connector_config_path(),
            api_token=auth_token,
        )
    except Exception:
        logger.warning("Remote connector startup failed", exc_info=True)
        connector_service = None
    try:
        logger.info("Creating native desktop window")
        webview.create_window(
            "Bigbox AI Agent",
            (
                f"http://{host}:{port}/?token={auth_token}"
                if auth_token
                else f"http://{host}:{port}"
            ),
            width=1440,
            height=900,
            min_size=(960, 640),
            text_select=True,
        )
        logger.info("Starting native desktop event loop")
        webview.start(private_mode=False)
        logger.info("Native desktop event loop exited")
    finally:
        if connector_service is not None:
            connector_thread, connector_stop = connector_service
            connector_stop.set()
            connector_thread.join(timeout=3)
        server.should_exit = True
        thread.join(timeout=5)

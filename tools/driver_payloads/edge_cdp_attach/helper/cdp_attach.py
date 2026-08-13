"""edge_cdp_attach driver helper: loopback-only CDP control of the user's browser.

Launches the installed Edge/Chrome with a dedicated Bigbox profile directory and
a 127.0.0.1-only DevTools port, then serves observe/navigate/act commands over
the Chrome DevTools Protocol. Page content never leaves the browser process:
observations return origin + title + in-page content hashes only.

Every command prints one JSON object on stdout. On failure the JSON carries
{"ok": false, "error_code": ..., "error": ...} and the process exits non-zero.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import shutil
import socket
import struct
import subprocess
import time
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

STATE_FILE = "cdp_state.json"
DEFAULT_TIMEOUT = 20.0

# In-page FNV-1a hash of the serialized DOM: content stays inside the browser.
OBSERVE_EXPRESSION = """
(() => {
  const root = document.documentElement;
  const text = root ? root.outerHTML : "";
  let hash = 0x811c9dc5;
  for (let index = 0; index < text.length; index += 1) {
    hash ^= text.charCodeAt(index);
    hash = Math.imul(hash, 0x01000193) >>> 0;
  }
  return JSON.stringify({
    title: document.title,
    url: location.href,
    domHash: hash.toString(16).padStart(8, "0"),
    readyState: document.readyState,
    elements: document.querySelectorAll("*").length
  });
})()
"""

KEY_EVENTS = {
    "enter": {"windowsVirtualKeyCode": 13, "key": "Enter", "text": "\r"},
    "tab": {"windowsVirtualKeyCode": 9, "key": "Tab"},
    "escape": {"windowsVirtualKeyCode": 27, "key": "Escape"},
    "backspace": {"windowsVirtualKeyCode": 8, "key": "Backspace"},
}


class HelperError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _emit(payload: dict, *, ok: bool = True) -> int:
    # ensure_ascii: page titles may contain characters the console cannot print.
    print(json.dumps({"ok": ok, **payload}, ensure_ascii=True))
    return 0 if ok else 1


def _fail(exc: HelperError) -> int:
    return _emit({"error_code": exc.code, "error": str(exc)}, ok=False)


def _state_path(profile: Path) -> Path:
    return profile / STATE_FILE


def _load_state(profile: Path) -> dict:
    path = _state_path(profile)
    if not path.is_file():
        raise HelperError("backend_not_running", f"No driver state in {profile}")
    return json.loads(path.read_text(encoding="utf-8"))


def _http_json(url: str, *, method: str = "GET", timeout: float = 5.0) -> object:
    request = urllib.request.Request(url, method=method)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def _origin(url: str) -> str:
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        raise HelperError("url_invalid", f"Only http(s) URLs are allowed: {url!r}")
    port = parts.port
    default = 443 if parts.scheme == "https" else 80
    netloc = parts.hostname.lower() if port in (None, default) else f"{parts.hostname.lower()}:{port}"
    return f"{parts.scheme}://{netloc}"


class _WebSocket:
    """Minimal RFC 6455 client: enough for loopback DevTools text frames."""

    def __init__(self, url: str, *, timeout: float = DEFAULT_TIMEOUT) -> None:
        parts = urlsplit(url)
        if parts.scheme != "ws" or parts.hostname not in {"127.0.0.1", "localhost"}:
            raise HelperError("websocket_url_refused", f"Refusing non-loopback CDP socket: {url}")
        self._socket = socket.create_connection(
            (parts.hostname, parts.port or 80), timeout=timeout
        )
        self._socket.settimeout(timeout)
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        handshake = (
            f"GET {parts.path} HTTP/1.1\r\n"
            f"Host: {parts.hostname}:{parts.port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        )
        self._socket.sendall(handshake.encode("ascii"))
        response = b""
        while b"\r\n\r\n" not in response:
            chunk = self._socket.recv(4096)
            if not chunk:
                break
            response += chunk
        if b" 101 " not in response.split(b"\r\n", 1)[0]:
            raise HelperError("websocket_handshake_failed", response[:120].decode("latin-1"))

    def close(self) -> None:
        try:
            self._socket.close()
        except OSError:
            pass

    def _recv_exact(self, count: int) -> bytes:
        data = b""
        while len(data) < count:
            chunk = self._socket.recv(count - len(data))
            if not chunk:
                raise HelperError("websocket_closed", "CDP socket closed mid-frame")
            data += chunk
        return data

    def send_text(self, payload: str) -> None:
        data = payload.encode("utf-8")
        header = bytearray([0x81])
        length = len(data)
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header += struct.pack(">H", length)
        else:
            header.append(0x80 | 127)
            header += struct.pack(">Q", length)
        mask = os.urandom(4)
        header += mask
        masked = bytes(byte ^ mask[index % 4] for index, byte in enumerate(data))
        self._socket.sendall(bytes(header) + masked)

    def recv_text(self) -> str:
        message = bytearray()
        while True:
            first, second = self._recv_exact(2)
            final = bool(first & 0x80)
            opcode = first & 0x0F
            masked = bool(second & 0x80)
            length = second & 0x7F
            if length == 126:
                length = struct.unpack(">H", self._recv_exact(2))[0]
            elif length == 127:
                length = struct.unpack(">Q", self._recv_exact(8))[0]
            mask = self._recv_exact(4) if masked else b""
            payload = self._recv_exact(length)
            if masked:
                payload = bytes(byte ^ mask[index % 4] for index, byte in enumerate(payload))
            if opcode == 0x8:
                raise HelperError("websocket_closed", "CDP socket sent a close frame")
            if opcode == 0x9:  # ping -> pong
                header = bytearray([0x8A, 0x80 | len(payload)])
                pong_mask = os.urandom(4)
                header += pong_mask
                masked_pong = bytes(
                    byte ^ pong_mask[index % 4] for index, byte in enumerate(payload)
                )
                self._socket.sendall(bytes(header) + masked_pong)
                continue
            if opcode in {0x0, 0x1, 0x2}:
                message += payload
                if final:
                    return message.decode("utf-8")


class _CDP:
    def __init__(self, websocket_url: str, *, timeout: float = DEFAULT_TIMEOUT) -> None:
        self._socket = _WebSocket(websocket_url, timeout=timeout)
        self._timeout = timeout
        self._next_id = 0

    def close(self) -> None:
        self._socket.close()

    def call(self, method: str, params: dict | None = None) -> dict:
        self._next_id += 1
        request_id = self._next_id
        self._socket.send_text(
            json.dumps({"id": request_id, "method": method, "params": params or {}})
        )
        deadline = time.monotonic() + self._timeout
        while time.monotonic() < deadline:
            message = json.loads(self._socket.recv_text())
            if message.get("id") != request_id:
                continue
            if "error" in message:
                raise HelperError("cdp_error", json.dumps(message["error"])[:200])
            return message.get("result") or {}
        raise HelperError("cdp_timeout", f"Timed out waiting for {method}")

    def evaluate(self, expression: str) -> str:
        result = self.call(
            "Runtime.evaluate",
            {"expression": expression, "returnByValue": True, "awaitPromise": True},
        )
        value = (result.get("result") or {}).get("value")
        if not isinstance(value, str):
            raise HelperError("evaluate_failed", f"Unexpected evaluate result: {result!r}"[:200])
        return value


def _find_browser() -> str:
    env = os.environ
    candidates = [
        *(env.get(root, "") + r"\Microsoft\Edge\Application\msedge.exe"
          for root in ("ProgramFiles(x86)", "ProgramFiles", "LocalAppData")),
        *(env.get(root, "") + r"\Google\Chrome\Application\chrome.exe"
          for root in ("ProgramFiles(x86)", "ProgramFiles", "LocalAppData")),
    ]
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return candidate
    for name in ("msedge.exe", "msedge", "chrome.exe", "chrome", "chromium"):
        found = shutil.which(name)
        if found:
            return found
    raise HelperError("browser_not_found", "No installed Edge/Chrome executable found")


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def _targets(port: int) -> list[dict]:
    payload = _http_json(f"http://127.0.0.1:{port}/json/list")
    return [item for item in payload if item.get("type") == "page"]


def _pick_target(port: int, state: dict) -> dict:
    pages = _targets(port)
    if not pages:
        raise HelperError("no_page_target", "Browser has no page target")
    active = state.get("active_target")
    for page in pages:
        if page.get("id") == active:
            return page
    if active:
        raise HelperError("no_page_target", "Active page target is gone")
    return pages[0]


def _connect(profile: Path) -> tuple[dict, dict, _CDP]:
    state = _load_state(profile)
    port = int(state["port"])
    target = _pick_target(port, state)
    socket_url = target.get("webSocketDebuggerUrl")
    if not socket_url:
        raise HelperError("no_page_target", "Page target has no debugger socket")
    return state, target, _CDP(socket_url)


def _observe_payload(client: _CDP, target: dict) -> dict:
    info = json.loads(client.evaluate(OBSERVE_EXPRESSION))
    return {
        "origin": _origin(info["url"]),
        "title": info["title"][:200],
        "dom_hash": info["domHash"],
        "ready_state": info["readyState"],
        "element_count": info["elements"],
        "target_id": target.get("id"),
    }


def cmd_launch(args: argparse.Namespace) -> dict:
    profile = Path(args.profile)
    profile.mkdir(parents=True, exist_ok=True)
    browser = args.browser or _find_browser()
    port = args.port or _free_port()
    command = [
        browser,
        f"--remote-debugging-port={port}",
        "--remote-debugging-address=127.0.0.1",
        f"--user-data-dir={profile}",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-session-crashed-bubble",
    ]
    if args.headless:
        command.append("--headless=new")
    # Dedicated Bigbox profile: no extensions, no first-run/sync UI.
    command.append("--disable-extensions")
    command.append("about:blank")
    process = subprocess.Popen(
        command,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    deadline = time.monotonic() + 20
    version: dict = {}
    while time.monotonic() < deadline:
        try:
            version = _http_json(f"http://127.0.0.1:{port}/json/version", timeout=2)
            break
        except Exception:  # noqa: BLE001 - browser may still be starting
            if process.poll() is not None:
                raise HelperError(
                    "browser_exited", f"Browser exited during launch (code {process.returncode})"
                ) from None
            time.sleep(0.25)
    if not version:
        process.terminate()
        raise HelperError("launch_timeout", "DevTools port did not answer within 20s")
    pages = _targets(port)
    state = {
        "port": port,
        "pid": process.pid,
        "browser": Path(browser).name,
        "browser_version": version.get("Browser", ""),
        "headless": bool(args.headless),
        "active_target": pages[0].get("id") if pages else None,
        "started_at": time.time(),
    }
    _state_path(profile).write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    return {
        "port": port,
        "pid": process.pid,
        "browser": state["browser"],
        "browser_version": state["browser_version"],
        "headless": state["headless"],
    }


def cmd_status(args: argparse.Namespace) -> dict:
    profile = Path(args.profile)
    state = _load_state(profile)
    try:
        version = _http_json(f"http://127.0.0.1:{state['port']}/json/version", timeout=2)
    except Exception:  # noqa: BLE001 - any failure means the backend is gone
        return {"alive": False, "port": state["port"]}
    return {
        "alive": True,
        "port": state["port"],
        "pid": state.get("pid"),
        "browser_version": version.get("Browser", ""),
    }


def cmd_observe(args: argparse.Namespace) -> dict:
    profile = Path(args.profile)
    state, target, client = _connect(profile)
    try:
        payload = _observe_payload(client, target)
    finally:
        client.close()
    pages = _targets(int(state["port"]))
    payload["targets"] = [
        {"id": page.get("id"), "origin": _origin(page.get("url", "about:blank"))
         if page.get("url", "").startswith(("http://", "https://")) else "about:blank",
         "title": str(page.get("title", ""))[:200]}
        for page in pages
    ]
    return payload


def cmd_navigate(args: argparse.Namespace) -> dict:
    profile = Path(args.profile)
    origin = _origin(args.url)  # validates scheme early
    state, target, client = _connect(profile)
    try:
        client.call("Page.enable")
        client.call("Page.navigate", {"url": args.url})
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            info = json.loads(client.evaluate(OBSERVE_EXPRESSION))
            if info["readyState"] == "complete":
                break
            time.sleep(0.25)
        payload = _observe_payload(client, target)
    finally:
        client.close()
    state["active_target"] = target.get("id")
    _state_path(profile).write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    payload["navigated"] = origin
    return payload


def cmd_act(args: argparse.Namespace) -> dict:
    profile = Path(args.profile)
    _state, target, client = _connect(profile)
    try:
        action = args.action
        if action == "click":
            if not args.selector:
                raise HelperError("selector_required", "click requires --selector")
            script = (
                "(() => { const el = document.querySelector("
                + json.dumps(args.selector)
                + "); if (!el) return 'not_found';"
                " el.scrollIntoView({block: 'center'}); el.click(); return 'clicked'; })()"
            )
            outcome = client.evaluate(script)
            if outcome != "clicked":
                raise HelperError("target_not_found", f"No element matches {args.selector!r}")
        elif action == "fill":
            if not args.selector:
                raise HelperError("selector_required", "fill requires --selector")
            script = (
                "(() => { const el = document.querySelector("
                + json.dumps(args.selector)
                + "); if (!el) return 'not_found'; el.focus();"
                " el.value = "
                + json.dumps(args.text)
                + "; el.dispatchEvent(new Event('input', {bubbles: true}));"
                " el.dispatchEvent(new Event('change', {bubbles: true})); return 'filled'; })()"
            )
            outcome = client.evaluate(script)
            if outcome != "filled":
                raise HelperError("target_not_found", f"No element matches {args.selector!r}")
        elif action == "press":
            key = KEY_EVENTS.get(args.key.strip().lower())
            if key is None:
                raise HelperError("key_unsupported", f"Supported keys: {sorted(KEY_EVENTS)}")
            base = {"windowsVirtualKeyCode": key["windowsVirtualKeyCode"], "key": key["key"]}
            if "text" in key:
                client.call("Input.dispatchKeyEvent", {"type": "keyDown", **base, "text": key["text"]})
            else:
                client.call("Input.dispatchKeyEvent", {"type": "rawKeyDown", **base})
            client.call("Input.dispatchKeyEvent", {"type": "keyUp", **base})
        elif action == "scroll":
            client.evaluate(f"window.scrollBy({int(args.dx)}, {int(args.dy)}); 'scrolled'")
        else:
            raise HelperError("action_unsupported", f"Unsupported action: {action}")
        payload = _observe_payload(client, target)
    finally:
        client.close()
    return {"action": action, "performed": True, **payload}


def cmd_stop(args: argparse.Namespace) -> dict:
    profile = Path(args.profile)
    state = _load_state(profile)
    pid = int(state.get("pid") or 0)
    stopped = False
    if pid:
        try:
            import ctypes

            handle = ctypes.windll.kernel32.OpenProcess(0x0001, False, pid)
            if handle:
                stopped = bool(ctypes.windll.kernel32.TerminateProcess(handle, 0))
                ctypes.windll.kernel32.CloseHandle(handle)
        except (AttributeError, OSError):
            pass
    _state_path(profile).unlink(missing_ok=True)
    return {"stopped": stopped, "pid": pid}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("status", "observe", "stop"):
        sub = commands.add_parser(name)
        sub.add_argument("--profile", required=True)
    launch = commands.add_parser("launch")
    launch.add_argument("--profile", required=True)
    launch.add_argument("--port", type=int, default=0)
    launch.add_argument("--browser", default="")
    launch.add_argument("--headless", action="store_true")
    navigate = commands.add_parser("navigate")
    navigate.add_argument("--profile", required=True)
    navigate.add_argument("--url", required=True)
    act = commands.add_parser("act")
    act.add_argument("--profile", required=True)
    act.add_argument("--action", required=True,
                     choices=["click", "fill", "press", "scroll"])
    act.add_argument("--selector", default="")
    act.add_argument("--text", default="")
    act.add_argument("--key", default="")
    act.add_argument("--dx", type=int, default=0)
    act.add_argument("--dy", type=int, default=0)
    args = parser.parse_args(argv)
    handlers = {
        "launch": cmd_launch,
        "status": cmd_status,
        "observe": cmd_observe,
        "navigate": cmd_navigate,
        "act": cmd_act,
        "stop": cmd_stop,
    }
    try:
        return _emit(handlers[args.command](args))
    except HelperError as exc:
        return _fail(exc)
    except Exception as exc:  # noqa: BLE001 - CLI boundary must report, not crash
        return _fail(HelperError("helper_error", f"{type(exc).__name__}: {exc}"))


if __name__ == "__main__":
    raise SystemExit(main())

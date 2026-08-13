"""windows_uia driver helper: foreground-window observation and gated input.

Stdlib-only (ctypes) helper for the built-in Computer Use driver. Observation
returns foreground window metadata plus a SHA-256 of the captured screen pixels
— the image itself is never written to disk or returned. Actions are simple
SendInput-based mouse/keyboard events; the agent layer gates every act behind a
same-run observation and the approval broker.

Every command prints one JSON object on stdout. On failure the JSON carries
{"ok": false, "error_code": ..., "error": ...} and the process exits non-zero.
Windows only.
"""

from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import sys
from ctypes import wintypes
from typing import ClassVar

user32 = ctypes.windll.user32 if sys.platform == "win32" else None
gdi32 = ctypes.windll.gdi32 if sys.platform == "win32" else None
kernel32 = ctypes.windll.kernel32 if sys.platform == "win32" else None

VK_KEYS = {
    "enter": 0x0D,
    "tab": 0x09,
    "escape": 0x1B,
    "backspace": 0x08,
    "delete": 0x2E,
    "space": 0x20,
    "up": 0x26,
    "down": 0x28,
    "left": 0x25,
    "right": 0x27,
}

KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
SRCCOPY = 0x00CC0020
DIB_RGB_COLORS = 0
BI_RGB = 0


class HelperError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _emit(payload: dict, *, ok: bool = True) -> int:
    # ensure_ascii: window titles may contain characters the console cannot print.
    print(json.dumps({"ok": ok, **payload}, ensure_ascii=True))
    return 0 if ok else 1


def _require_windows() -> None:
    if sys.platform != "win32":
        raise HelperError("requires_windows", "windows_uia only runs on Windows")


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 3)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.POINTER(wintypes.ULONG)),
    ]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.POINTER(wintypes.ULONG)),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_: ClassVar[list] = [("ki", KEYBDINPUT), ("mi", MOUSEINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("union", _INPUT_UNION)]


def _foreground_window() -> dict:
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        raise HelperError("no_foreground_window", "No foreground window")
    length = user32.GetWindowTextLengthW(hwnd)
    buffer = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buffer, length + 1)
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    process = ""
    handle = kernel32.OpenProcess(0x1000, False, pid.value)  # QUERY_LIMITED_INFORMATION
    if handle:
        name = ctypes.create_unicode_buffer(260)
        size = wintypes.DWORD(260)
        if kernel32.QueryFullProcessImageNameW(handle, 0, name, ctypes.byref(size)):
            process = name.value.rsplit("\\", 1)[-1]
        kernel32.CloseHandle(handle)
    rect = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    return {
        "hwnd": hwnd,
        "title": buffer.value[:200],
        "process": process,
        "rect": {"left": rect.left, "top": rect.top, "right": rect.right, "bottom": rect.bottom},
    }


def _screen_capture_hash() -> dict:
    left = user32.GetSystemMetrics(76)  # SM_XVIRTUALSCREEN
    top = user32.GetSystemMetrics(77)
    width = user32.GetSystemMetrics(78)
    height = user32.GetSystemMetrics(79)
    screen_dc = user32.GetDC(None)
    memory_dc = gdi32.CreateCompatibleDC(screen_dc)
    bitmap = gdi32.CreateCompatibleBitmap(screen_dc, width, height)
    old = gdi32.SelectObject(memory_dc, bitmap)
    try:
        gdi32.BitBlt(memory_dc, 0, 0, width, height, screen_dc, left, top, SRCCOPY)
        info = BITMAPINFO()
        info.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        info.bmiHeader.biWidth = width
        info.bmiHeader.biHeight = -height  # top-down rows
        info.bmiHeader.biPlanes = 1
        info.bmiHeader.biBitCount = 32
        info.bmiHeader.biCompression = BI_RGB
        pixels = ctypes.create_string_buffer(width * height * 4)
        rows = gdi32.GetDIBits(
            memory_dc, bitmap, 0, height, pixels, ctypes.byref(info), DIB_RGB_COLORS
        )
        if rows != height:
            raise HelperError("capture_failed", f"GetDIBits returned {rows} of {height} rows")
        digest = hashlib.sha256(pixels.raw).hexdigest()
    finally:
        gdi32.SelectObject(memory_dc, old)
        gdi32.DeleteObject(bitmap)
        gdi32.DeleteDC(memory_dc)
        user32.ReleaseDC(None, screen_dc)
    return {"width": width, "height": height, "sha256": digest}


def cmd_observe(_args: argparse.Namespace) -> dict:
    _require_windows()
    return {
        "foreground": _foreground_window(),
        "screen": _screen_capture_hash(),
        "content_retained": False,
    }


def _send_input(entries: list[INPUT]) -> None:
    array = (INPUT * len(entries))(*entries)
    sent = user32.SendInput(len(entries), array, ctypes.sizeof(INPUT))
    if sent != len(entries):
        raise HelperError("input_failed", f"SendInput delivered {sent} of {len(entries)} events")


def _keyboard_event(vk: int, scan: int, flags: int) -> INPUT:
    entry = INPUT()
    entry.type = 1  # INPUT_KEYBOARD
    entry.union.ki = KEYBDINPUT(vk, scan, flags, 0, None)
    return entry


def _mouse_event(flags: int) -> INPUT:
    entry = INPUT()
    entry.type = 0  # INPUT_MOUSE
    entry.union.mi = MOUSEINPUT(0, 0, 0, flags, 0, None)
    return entry


def cmd_act(args: argparse.Namespace) -> dict:
    _require_windows()
    action = args.action
    if action == "left_click":
        if not user32.SetCursorPos(int(args.x), int(args.y)):
            raise HelperError("input_failed", f"SetCursorPos({args.x}, {args.y}) failed")
        _send_input([_mouse_event(MOUSEEVENTF_LEFTDOWN), _mouse_event(MOUSEEVENTF_LEFTUP)])
    elif action == "type":
        if not args.text:
            raise HelperError("text_required", "type requires --text")
        # Iterate UTF-16 code units so astral characters arrive as surrogate pairs.
        raw = args.text.encode("utf-16-le")
        events = []
        for offset in range(0, len(raw), 2):
            unit = raw[offset] | (raw[offset + 1] << 8)
            events.append(_keyboard_event(0, unit, KEYEVENTF_UNICODE))
            events.append(_keyboard_event(0, unit, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP))
        _send_input(events)
    elif action == "press":
        vk = VK_KEYS.get(args.key.strip().lower())
        if vk is None:
            raise HelperError("key_unsupported", f"Supported keys: {sorted(VK_KEYS)}")
        _send_input([_keyboard_event(vk, 0, 0), _keyboard_event(vk, 0, KEYEVENTF_KEYUP)])
    else:
        raise HelperError("action_unsupported", f"Unsupported action: {action}")
    return {"action": action, "performed": True, "foreground": _foreground_window()}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("observe")
    act = commands.add_parser("act")
    act.add_argument("--action", required=True, choices=["left_click", "type", "press"])
    act.add_argument("--x", type=int, default=0)
    act.add_argument("--y", type=int, default=0)
    act.add_argument("--text", default="")
    act.add_argument("--key", default="")
    args = parser.parse_args(argv)
    handlers = {"observe": cmd_observe, "act": cmd_act}
    try:
        return _emit(handlers[args.command](args))
    except HelperError as exc:
        return _emit({"error_code": exc.code, "error": str(exc)}, ok=False)
    except Exception as exc:  # noqa: BLE001 - CLI boundary must report, not crash
        return _emit(
            {"error_code": "helper_error", "error": f"{type(exc).__name__}: {exc}"}, ok=False
        )


if __name__ == "__main__":
    raise SystemExit(main())

"""Interactive entry point for Bigbox-AI-Agent v0.1."""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from pathlib import Path

from config import get_settings
from core.graph import AgentGraph, build_graph

logger = logging.getLogger(__name__)
_NULL_STREAMS: list[object] = []


def ensure_windowed_streams() -> None:
    """Give console-oriented libraries safe streams in windowed builds."""
    for name in ("stdout", "stderr"):
        if getattr(sys, name) is None:
            # This process-lifetime stream must remain open for logging libraries.
            stream = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115
            _NULL_STREAMS.append(stream)
            setattr(sys, name, stream)


def prepare_packaged_workspace() -> Path | None:
    """Run a release executable against its authoritative source workspace."""
    if not getattr(sys, "frozen", False):
        return None
    executable_dir = Path(sys.executable).resolve().parent
    for candidate in (executable_dir, *executable_dir.parents):
        if (
            (candidate / "pyproject.toml").is_file()
            and (candidate / "main.py").is_file()
            and (candidate / "memory").is_dir()
        ):
            os.chdir(candidate)
            return candidate
    return None


def run_once(user_input: str, runtime: AgentGraph | None = None) -> dict:
    """Run one request through Manager -> Router -> Sub Agent."""
    runtime = runtime or build_graph()
    state = runtime.invoke(user_input)
    return {
        "manager": state["manager_result"],
        "routing": {
            "task_type": state["task_type"],
            "selected_agent": state["selected_agent"],
            "reason": state["route_reason"],
        },
        "output": state["final_result"],
    }


def main() -> None:
    """Start one-shot or interactive command-line mode."""
    ensure_windowed_streams()
    parser = argparse.ArgumentParser(description="Bigbox personal AI operating system")
    parser.add_argument("--once", help="Run one request and exit")
    parser.add_argument(
        "--web",
        action="store_true",
        help="Start the local browser-based operations console",
    )
    parser.add_argument(
        "--desktop",
        action="store_true",
        help="Open Bigbox in a native desktop window",
    )
    args = parser.parse_args()

    packaged_desktop = bool(getattr(sys, "frozen", False)) and not (
        args.once or args.web or args.desktop
    )
    if packaged_desktop:
        prepare_packaged_workspace()
    settings = get_settings()
    if args.desktop or packaged_desktop:
        from desktop import run_desktop

        run_desktop()
        return
    if args.web:
        import uvicorn

        if sys.stdout is not None:
            print(
                f"Bigbox Web Console: http://{settings.web_host}:{settings.web_port}"
            )
        uvicorn.run(
            "web.app:app",
            host=settings.web_host,
            port=settings.web_port,
            reload=False,
        )
        return

    runtime = build_graph(settings)
    logging.basicConfig(
        level=getattr(logging, settings.log_level.upper(), logging.INFO),
        format="%(asctime)s | %(levelname)s | %(message)s",
    )
    model_mode = settings.active_provider
    memory_mode = runtime.memory.backend_name
    print(
        f"{settings.app_name} v{settings.app_version} "
        f"[{model_mode}模式 | memory={memory_mode}]"
    )

    if args.once:
        print(json.dumps(run_once(args.once, runtime), ensure_ascii=False, indent=2))
        return

    print("输入任务开始，输入 exit / quit / 退出 结束。")
    while True:
        try:
            user_input = input("\nYou > ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\n再见。")
            break
        if not user_input:
            continue
        if user_input.casefold() in {"exit", "quit", "退出"}:
            print("再见。")
            break
        try:
            print(json.dumps(run_once(user_input, runtime), ensure_ascii=False, indent=2))
        except Exception as exc:
            logger.exception("Agent workflow failed")
            print(f"系统执行失败：{exc}")


if __name__ == "__main__":
    main()

"""Interactive entry point for Bigbox-AI-Agent."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
import traceback
from datetime import datetime
from pathlib import Path

from config import get_settings
from core.graph import AgentGraph, build_graph
from core.safety.approval import ApprovalBroker
from web.auth import generate_session_token

logger = logging.getLogger(__name__)
_NULL_STREAMS: list[object] = []
_PACKAGED_LOG_PATH: Path | None = None


def ensure_windowed_streams() -> None:
    """Give console-oriented libraries safe streams in windowed builds."""
    for name in ("stdout", "stderr"):
        if getattr(sys, name) is None:
            # This process-lifetime stream must remain open for logging libraries.
            stream = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115
            _NULL_STREAMS.append(stream)
            setattr(sys, name, stream)


def packaged_desktop_log_path() -> Path:
    """Return a writable, user-visible log path for windowed releases."""
    local_app_data = os.environ.get("LOCALAPPDATA")
    base = (
        Path(local_app_data)
        if local_app_data
        else Path.home() / "AppData" / "Local"
    )
    return base / "Bigbox-AI-Agent" / "logs" / "desktop-startup.log"


def configure_packaged_desktop_logging() -> Path:
    """Persist startup diagnostics that a console-free build would hide."""
    global _PACKAGED_LOG_PATH

    path = packaged_desktop_log_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    root_logger = logging.getLogger()
    for handler in root_logger.handlers:
        if getattr(handler, "_bigbox_desktop_log", False):
            _PACKAGED_LOG_PATH = path
            return path
    handler = logging.FileHandler(path, encoding="utf-8")
    handler._bigbox_desktop_log = True  # type: ignore[attr-defined]
    handler.setFormatter(
        logging.Formatter("%(asctime)s | %(levelname)s | %(name)s | %(message)s")
    )
    root_logger.addHandler(handler)
    root_logger.setLevel(logging.INFO)
    _PACKAGED_LOG_PATH = path
    logger.info(
        "Packaged desktop startup: executable=%s cwd=%s",
        sys.executable,
        Path.cwd(),
    )
    return path


def report_packaged_startup_failure(exc: BaseException) -> Path | None:
    """Record and display a fatal packaged-desktop startup error."""
    path = _PACKAGED_LOG_PATH or packaged_desktop_log_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as stream:
            stream.write(
                f"\n{datetime.now().astimezone().isoformat()} "
                "| FATAL | Packaged desktop startup failed\n"
            )
            stream.writelines(
                traceback.format_exception(type(exc), exc, exc.__traceback__)
            )
    except OSError:
        path = None

    if sys.platform == "win32":
        try:
            import ctypes

            detail = str(exc).strip() or type(exc).__name__
            log_hint = f"\n\n诊断日志：{path}" if path is not None else ""
            ctypes.windll.user32.MessageBoxW(
                None,
                f"Bigbox 启动失败：{detail}{log_hint}",
                "Bigbox AI Agent 启动失败",
                0x10,
            )
        except Exception:
            logger.debug("Unable to display startup failure dialog", exc_info=True)
    return path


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


def run_once(
    user_input: str,
    runtime: AgentGraph | None = None,
    *,
    approval_broker: ApprovalBroker | None = None,
    progress_callback=None,
) -> dict:
    """Run one request through Manager -> Router -> Sub Agent."""
    runtime = runtime or build_graph()
    state = runtime.invoke(
        user_input,
        approval_broker=approval_broker,
        progress_callback=progress_callback,
    )
    result = {
        "manager": state["manager_result"],
        "routing": {
            "task_type": state["task_type"],
            "selected_agent": state["selected_agent"],
            "reason": state["route_reason"],
        },
        "output": state["final_result"],
    }
    blocked = [
        item
        for item in state["final_result"].get("tool_trace", [])
        if item.get("approval") in {"denied", "timeout", "cancelled"}
    ]
    if blocked:
        result["approval_notice"] = (
            "检测到高危操作已拦截；请在桌面端批准后重新执行。"
        )
    return result


async def run_automation_worker(settings) -> int:
    """Claim durable due work once, using the same runtime dependencies as Web."""
    from capabilities.manager import CapabilityManager
    from context.message_queue import MessageQueue
    from core.automation_wake import WindowsAutomationWake
    from core.project_guidance import ProjectGuidanceLoader
    from core.project_profiles import ProjectProfileStore
    from web.runtime import RunRegistry, RuntimeContainer

    manager = CapabilityManager(
        runtime_workspace=settings.resolved_agent_workspace,
        admin_policy_path=settings.managed_permission_policy_path,
        managed_hook_config_paths=(
            [settings.managed_hook_config_path]
            if settings.managed_hook_config_path is not None
            else None
        ),
    )
    container = RuntimeContainer(
        settings,
        RunRegistry(),
        capability_manager=manager,
        message_queue=MessageQueue(),
        project_profiles=ProjectProfileStore(
            settings.bigbox_memory_dir / "project_profiles.sqlite"
        ),
        guidance_loader=ProjectGuidanceLoader(),
        automation_wake=WindowsAutomationWake(settings.resolved_agent_workspace),
    )
    await container.start(background_workers=False)
    try:
        completed = await container.automation_scheduler.run_due()
        if settings.goal_continuation_enabled:
            # One bounded claim batch against the Goal database; crash recovery
            # and duplicate OS triggers stay safe through the durable lease.
            completed += await container.goal_continuation_worker.run_due()
        return completed
    finally:
        await container.shutdown()


def cli_approval_callback(broker: ApprovalBroker):
    """Build a synchronous, default-deny approval prompt for interactive CLI."""

    def notify(event: dict) -> None:
        if event.get("type") != "approval_required":
            return
        print("\n检测到需要审批的工具调用")
        print(f"工具：{event.get('tool_name') or event.get('tool')}")
        print(f"风险：{event.get('risk_level')}")
        print(f"说明：{event.get('summary')}")
        preview = event.get("arguments_preview") or {}
        for key, value in preview.items():
            print(f"  {key}: {value}")
        try:
            approved = input("批准执行？[y/N] ").strip().casefold() in {
                "y",
                "yes",
            }
        except (EOFError, KeyboardInterrupt):
            approved = False
            print()
        broker.resolve(str(event["approval_id"]), approved)

    return notify


def main() -> None:
    """Start one-shot or interactive command-line mode."""
    ensure_windowed_streams()
    parser = argparse.ArgumentParser(description="Bigbox personal AI operating system")
    parser.add_argument("--once", help="Run one request and exit")
    parser.add_argument(
        "--runtime-smoke-report",
        type=Path,
        help=argparse.SUPPRESS,
    )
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
    parser.add_argument("--automation-worker", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()

    packaged_desktop = bool(getattr(sys, "frozen", False)) and not (
        args.once or args.web or args.desktop or args.automation_worker
    )
    packaged_worker = bool(getattr(sys, "frozen", False)) and args.automation_worker
    if packaged_desktop or packaged_worker:
        configure_packaged_desktop_logging()
        prepare_packaged_workspace()
        logger.info("Packaged workspace prepared: cwd=%s", Path.cwd())
    settings = get_settings()
    if args.automation_worker:
        from desktop import acquire_background_instance

        if not acquire_background_instance():
            return
        asyncio.run(run_automation_worker(settings))
        return
    if args.runtime_smoke_report:
        args.runtime_smoke_report.parent.mkdir(parents=True, exist_ok=True)
        args.runtime_smoke_report.write_text(
            json.dumps(
                {
                    "app_version": settings.app_version,
                    "llm_provider": settings.llm_provider,
                    "active_provider": settings.active_provider,
                    "memory_backend": settings.memory_backend,
                    "knowledge_vector_enabled": settings.knowledge_vector_enabled,
                    "enable_mcp_tools": settings.enable_mcp_tools,
                    "bigbox_memory_dir": str(settings.bigbox_memory_dir.resolve()),
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
    if args.desktop or packaged_desktop:
        from desktop import run_desktop

        run_desktop()
        return
    if args.web:
        import uvicorn

        from web.app import create_app

        auth_token = (
            generate_session_token()
            if settings.web_auth_enabled
            else None
        )
        url = f"http://{settings.web_host}:{settings.web_port}/"
        if auth_token:
            url = f"{url}?token={auth_token}"
        if sys.stdout is not None:
            print(f"Bigbox Web Console: {url}")
            if auth_token is None:
                print("WARNING: Web authentication is disabled.")
        uvicorn.run(
            create_app(settings, auth_token=auth_token),
            host=settings.web_host,
            port=settings.web_port,
            reload=False,
            access_log=False,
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
        broker = ApprovalBroker(
            timeout_seconds=settings.approval_timeout_seconds,
            mode="auto_deny",
        )
        try:
            print(
                json.dumps(
                    run_once(
                        args.once,
                        runtime,
                        approval_broker=broker,
                    ),
                    ensure_ascii=False,
                    indent=2,
                )
            )
        finally:
            runtime.shutdown()
        return

    print("输入任务开始，输入 exit / quit / 退出 结束。")
    approval_callback = cli_approval_callback(runtime.approval_broker)
    try:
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
                print(
                    json.dumps(
                        run_once(
                            user_input,
                            runtime,
                            progress_callback=approval_callback,
                        ),
                        ensure_ascii=False,
                        indent=2,
                    )
                )
            except Exception as exc:
                logger.exception("Agent workflow failed")
                print(f"系统执行失败：{exc}")
    finally:
        runtime.shutdown()


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        if getattr(sys, "frozen", False):
            report_packaged_startup_failure(error)
        raise

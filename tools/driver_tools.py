"""Driver-backed Browser/Computer tools assembled for the Work Agent.

Tools exist only while the matching built-in driver is installed and its
fingerprint verifies; every call re-verifies the driver first, so post-build
drift fails closed. Browser tools operate on a page-session binding: resuming a
persisted session wires the tools to that session (fresh run id, dedicated
profile, live backend) instead of merely issuing a run context. The agent layer
still enforces the observe-before-act evidence chain and approval policy via
the interaction/risk metadata attached here; helpers return origin + title +
hashes only, never page or screen content.
"""

from __future__ import annotations

import json
import socket
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

from langchain_core.tools import BaseTool

from core.interaction_drivers import (
    BROWSER_DRIVER,
    COMPUTER_DRIVER,
    DriverInstallManager,
)
from core.interaction_sessions import (
    InteractionSessionStore,
    normalize_origin,
)
from tools.interaction import InteractionSpec, set_interaction_spec
from tools.registry import ToolRegistry
from tools.risk import ToolRisk

HelperRunner = Callable[[list[str], float], dict[str, Any]]


class DriverToolError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


@dataclass(slots=True)
class DriverRunBinding:
    """Active page-session binding shared by the browser driver tools."""

    session_id: str
    run_id: str
    driver_id: str
    origin: str
    profile_ref: str


def _subprocess_runner(argv: list[str], timeout: float) -> dict[str, Any]:
    """Run a driver helper and parse its JSON envelope; fail closed on errors."""
    try:
        process = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired as exc:
        raise DriverToolError(
            "helper_timeout", f"Driver helper exceeded {timeout:.0f}s: {argv[1]}"
        ) from exc
    output = process.stdout.strip()
    try:
        payload = json.loads(output) if output else {}
    except json.JSONDecodeError as exc:
        raise DriverToolError(
            "helper_output_invalid", f"Driver helper returned non-JSON output: {output[:200]}"
        ) from exc
    if process.returncode != 0 or payload.get("ok") is False:
        raise DriverToolError(
            str(payload.get("error_code") or "helper_failed"),
            str(payload.get("error") or process.stderr.strip()[:300] or "helper failed"),
        )
    return payload


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


class DriverToolContext:
    """Shared state for the driver tools: install gate + session binding."""

    def __init__(
        self,
        manager: DriverInstallManager,
        *,
        sessions: InteractionSessionStore | None = None,
        runner: HelperRunner | None = None,
        thread_id: str = "work_agent",
    ) -> None:
        self.manager = manager
        self.sessions = sessions
        self._runner = runner or _subprocess_runner
        self.thread_id = thread_id
        self.binding: DriverRunBinding | None = None

    # -- install gate ---------------------------------------------------------
    def require_driver(self, driver_id: str) -> dict[str, Any]:
        """Re-verify the install tree; refuse drifted or missing drivers."""
        state = self.manager.verify(driver_id)
        if state["status"] == "drifted":
            raise DriverToolError(
                "driver_drifted",
                f"Driver {driver_id} changed since install; reinstall before use",
            )
        if state["status"] != "installed":
            raise DriverToolError(
                "driver_unavailable",
                f"Driver {driver_id} is {state['status']}; install it explicitly first",
            )
        return state

    def _entrypoint(self, driver_id: str) -> Path:
        root = self.manager.install_root / driver_id
        manifest = json.loads((root / "driver.json").read_text(encoding="utf-8"))
        entrypoint = root / str(manifest.get("entrypoint", ""))
        if not entrypoint.is_file():
            raise DriverToolError(
                "entrypoint_missing", f"Installed driver lacks {entrypoint.name}"
            )
        return entrypoint

    def run_helper(self, driver_id: str, *args: str, timeout: float = 30.0) -> dict[str, Any]:
        state = self.require_driver(driver_id)
        argv = [
            sys.executable,
            str(self._entrypoint(driver_id)),
            *args,
        ]
        payload = self._runner(argv, timeout)
        payload["driver_version"] = state["installed_version"]
        return payload

    # -- session binding --------------------------------------------------------
    def _profile_dir(self, profile_ref: str) -> Path:
        if self.sessions is None:
            raise DriverToolError("sessions_unavailable", "No interaction session store")
        return self.sessions.profiles_root / profile_ref

    def _require_binding(self) -> DriverRunBinding:
        if self.binding is None:
            raise DriverToolError(
                "no_active_session",
                "No page session is bound; open or resume a browser session first",
            )
        return self.binding

    def _bind_and_launch(self, binding: DriverRunBinding, *, headless: bool) -> dict[str, Any]:
        self.binding = binding
        args = [
            "launch",
            "--profile",
            str(self._profile_dir(binding.profile_ref)),
            "--port",
            str(_free_port()),
        ]
        if headless:
            args.append("--headless")
        backend = self.run_helper(binding.driver_id, *args, timeout=45.0)
        return {
            "session_id": binding.session_id,
            "run_id": binding.run_id,
            "driver_id": binding.driver_id,
            "driver_version": backend["driver_version"],
            "origin": binding.origin,
            "backend": {
                "port": backend.get("port"),
                "browser": backend.get("browser"),
                "browser_version": backend.get("browser_version"),
                "headless": backend.get("headless"),
            },
            "observation_required": True,
            "evidence_carried_over": False,
        }

    def open_session(self, origin: str, *, headless: bool = False) -> dict[str, Any]:
        """Create a fresh page session, launch its backend, and bind the tools."""
        self.require_driver(BROWSER_DRIVER)
        if self.sessions is None:
            raise DriverToolError("sessions_unavailable", "No interaction session store")
        session = self.sessions.create_session(
            surface="browser",
            driver_id=BROWSER_DRIVER,
            origin=origin,
            thread_id=self.thread_id,
        )
        binding = DriverRunBinding(
            session_id=session["session_id"],
            run_id=f"run_{uuid4().hex}",
            driver_id=BROWSER_DRIVER,
            origin=session["origin"],
            profile_ref=session["profile_ref"],
        )
        return self._bind_and_launch(binding, headless=headless)

    def resume(self, session_id: str, origin: str, *, headless: bool = False) -> dict[str, Any]:
        """Resume a persisted session and wire the tools to its fresh run."""
        self.require_driver(BROWSER_DRIVER)
        if self.sessions is None:
            raise DriverToolError("sessions_unavailable", "No interaction session store")
        resumed = self.sessions.resume_session(session_id, origin=origin)
        binding = DriverRunBinding(
            session_id=resumed["session_id"],
            run_id=resumed["run_id"],
            driver_id=resumed["driver_id"],
            origin=resumed["origin"],
            profile_ref=resumed["profile_ref"],
        )
        result = self._bind_and_launch(binding, headless=headless)
        result["resumed"] = True
        return result


def build_driver_tools(
    manager: DriverInstallManager,
    *,
    sessions: InteractionSessionStore | None = None,
    runner: HelperRunner | None = None,
    thread_id: str = "work_agent",
    context: DriverToolContext | None = None,
) -> list[BaseTool]:
    """Assemble driver-backed tools gated on installed + verified drivers."""
    registry = ToolRegistry()
    if context is None:
        context = DriverToolContext(
            manager, sessions=sessions, runner=runner, thread_id=thread_id
        )

    browser_ready = manager.verify(BROWSER_DRIVER)["status"] == "installed"
    if browser_ready and sessions is not None:

        def open_browser_session(origin: str, headless: bool = False) -> dict[str, Any]:
            """Create a new page session on an http(s) origin, launch the browser
            driver backend, and bind browser_observe/navigate/act to it."""
            return context.open_session(origin, headless=headless)

        registry.register_function(
            open_browser_session,
            name="open_browser_session",
            description=(
                "为指定的 http(s) 源创建页面会话，启动已安装的系统浏览器驱动"
                "（专用 profile、仅回环调试端口），并把 browser_observe/navigate/act "
                "绑定到该会话。仅当用户明确要求打开网页操作时使用。"
            ),
            risk=ToolRisk("execute", "创建页面会话并启动浏览器驱动", "conditional"),
        )

        def resume_browser_session(
            session_id: str, origin: str, headless: bool = False
        ) -> dict[str, Any]:
            """Resume a persisted page session (fresh run, no carried-over
            evidence), relaunch its backend, and bind the browser tools."""
            return context.resume(session_id, origin, headless=headless)

        registry.register_function(
            resume_browser_session,
            name="resume_browser_session",
            description=(
                "跨重启恢复一个已保存的页面会话：校验驱动未漂移、profile 归属与源一致，"
                "签发全新 run（旧证据不再授权任何操作），重启后端并绑定浏览器工具。"
            ),
            risk=ToolRisk("execute", "恢复已保存页面会话并启动浏览器驱动", "conditional"),
        )

        def browser_observe() -> dict[str, Any]:
            """Observe the bound page: origin, title, readiness, and DOM hash only."""
            binding = context._require_binding()
            return context.run_helper(
                binding.driver_id, "observe", "--profile",
                str(context._profile_dir(binding.profile_ref)),
            )

        tool = registry.register_function(
            browser_observe,
            name="browser_observe",
            description=(
                "观察当前绑定的页面，只返回源、标题、就绪状态和 DOM 摘要哈希，"
                "不返回页面内容。每次 act 之前必须先在同一 run 内重新 observe。"
            ),
            risk=ToolRisk("read", "观察当前页面（只保留摘要哈希）", "never"),
        )
        set_interaction_spec(tool, InteractionSpec("browser", "observe", "browser_observe"))

        def browser_navigate(url: str) -> dict[str, Any]:
            """Navigate the bound page to a URL on the session's origin."""
            binding = context._require_binding()
            if normalize_origin(url) != binding.origin:
                raise DriverToolError(
                    "origin_mismatch",
                    f"Session is bound to {binding.origin}; open a new session for {url}",
                )
            return context.run_helper(
                binding.driver_id, "navigate", "--profile",
                str(context._profile_dir(binding.profile_ref)), "--url", url,
            )

        tool = registry.register_function(
            browser_navigate,
            name="browser_navigate",
            description=(
                "把当前绑定页面导航到同源的另一个 URL。跨源导航会被拒绝；"
                "导航后如需操作必须重新 browser_observe。"
            ),
            risk=ToolRisk(
                "execute", "在已绑定页面会话中导航", "conditional",
                external_side_effect=True,
            ),
        )
        set_interaction_spec(
            tool, InteractionSpec("browser", "navigate", "browser_navigate")
        )

        def browser_act(
            action: str, selector: str = "", text: str = "", key: str = ""
        ) -> dict[str, Any]:
            """Act on the bound page: click/fill by selector, press a key, scroll."""
            binding = context._require_binding()
            args = [
                "act", "--profile", str(context._profile_dir(binding.profile_ref)),
                "--action", action, "--selector", selector, "--text", text, "--key", key,
            ]
            return context.run_helper(binding.driver_id, *args)

        tool = registry.register_function(
            browser_act,
            name="browser_act",
            description=(
                "在当前绑定页面执行动作：click/fill（需 selector）、press（enter/tab/"
                "escape/backspace）、scroll。必须先在同一 run 内 browser_observe；"
                "每次执行都经过运行时审批。"
            ),
            risk=ToolRisk(
                "execute", "在页面中执行点击/输入等操作", "always",
                external_side_effect=True,
            ),
        )
        set_interaction_spec(
            tool, InteractionSpec("browser", "act", "browser_act", True)
        )

    computer_ready = (
        sys.platform.startswith("win")
        and manager.verify(COMPUTER_DRIVER)["status"] == "installed"
    )
    if computer_ready:

        def computer_observe() -> dict[str, Any]:
            """Observe the foreground window and a screen-capture hash (no image)."""
            return context.run_helper(COMPUTER_DRIVER, "observe")

        tool = registry.register_function(
            computer_observe,
            name="computer_observe",
            description=(
                "观察前台窗口元数据（标题、进程、位置）和全屏截图哈希；"
                "截图只以哈希留存，不保存图像。每次 computer_act 前必须重新观察。"
            ),
            risk=ToolRisk("read", "观察前台窗口与屏幕哈希", "never"),
        )
        set_interaction_spec(
            tool, InteractionSpec("computer", "observe", "computer_observe")
        )

        def computer_act(
            action: str, x: int = 0, y: int = 0, text: str = "", key: str = ""
        ) -> dict[str, Any]:
            """Act on the foreground desktop: left_click at x/y, type text, press key."""
            args = [
                "act", "--action", action, "--x", str(x), "--y", str(y),
                "--text", text, "--key", key,
            ]
            return context.run_helper(COMPUTER_DRIVER, *args)

        tool = registry.register_function(
            computer_act,
            name="computer_act",
            description=(
                "对前台窗口执行键鼠动作：left_click（x/y）、type（text）、press（key）。"
                "必须先在同一 run 内 computer_observe；每次执行都经过运行时审批。"
            ),
            risk=ToolRisk(
                "execute", "控制前台窗口键鼠", "always",
                external_side_effect=True,
            ),
        )
        set_interaction_spec(
            tool, InteractionSpec("computer", "act", "computer_act", True)
        )

    return registry.all()

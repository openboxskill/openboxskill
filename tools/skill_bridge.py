"""Fail-closed adapters for trusted user-installed Skills."""

from __future__ import annotations

import re
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from langchain_core.tools import BaseTool

from capabilities.manager import CapabilityManager
from tools.registry import ToolRegistry
from tools.risk import ToolRisk

_WECHAT_SKILL_NAME = "fetch-wechat-article"
_WECHAT_TOOL_NAME = "fetch_wechat_article"
_WECHAT_FORMATS = frozenset({"markdown", "text", "json"})
_WECHAT_TIMEOUT_SECONDS = 45
_MAX_OUTPUT_CHARS = 120_000

ProcessRunner = Callable[..., Any]


def _trusted_wechat_entrypoint(
    capability_manager: CapabilityManager,
) -> Path | None:
    for skill in capability_manager.enabled_skills():
        skill_path = Path(str(skill.get("path") or "")).resolve()
        skill_name = str(skill.get("name") or "").strip().casefold()
        if (
            skill_name != _WECHAT_SKILL_NAME
            and skill_path.name.casefold() != _WECHAT_SKILL_NAME
        ):
            continue
        entrypoint = (skill_path / "scripts" / "fetch.mjs").resolve()
        if skill_path not in entrypoint.parents or not entrypoint.is_file():
            continue
        return entrypoint
    return None


def _validate_wechat_url(url: str) -> str:
    normalized = str(url).strip()
    if len(normalized) > 4_000:
        raise ValueError("A valid HTTPS WeChat article URL is required")
    try:
        parsed = urlparse(normalized)
        valid_port = parsed.port in {None, 443}
    except ValueError as exc:
        raise ValueError(
            "A valid HTTPS WeChat article URL is required"
        ) from exc
    if (
        parsed.scheme.casefold() != "https"
        or parsed.hostname is None
        or parsed.hostname.casefold() != "mp.weixin.qq.com"
        or parsed.username is not None
        or parsed.password is not None
        or not valid_port
        or not (
            parsed.path == "/s"
            or parsed.path.startswith("/s/")
        )
    ):
        raise ValueError("A valid HTTPS WeChat article URL is required")
    return normalized


def _bounded_output(output: str) -> str:
    normalized = re.sub(
        r"""^\s*id=(["'])js_content\1[^>]*>\s*""",
        "",
        output,
        count=1,
        flags=re.IGNORECASE,
    ).strip()
    if len(normalized) <= _MAX_OUTPUT_CHARS:
        return normalized
    return (
        normalized[:_MAX_OUTPUT_CHARS].rstrip()
        + "\n\n[内容过长，已截断]"
    )


def _safe_process_error(stderr: str, returncode: int) -> RuntimeError:
    summary = next(
        (
            line.strip()
            for line in str(stderr).splitlines()
            if line.strip()
        ),
        "",
    )[:300]
    suffix = f": {summary}" if summary else ""
    return RuntimeError(
        f"WeChat article fetch failed with exit code {returncode}{suffix}"
    )


def build_skill_tools(
    capability_manager: CapabilityManager,
    *,
    runner: ProcessRunner = subprocess.run,
    node_executable: str | None = None,
) -> list[BaseTool]:
    """Build executable tools only for enabled Skills with trusted adapters."""
    entrypoint = _trusted_wechat_entrypoint(capability_manager)
    node = node_executable or shutil.which("node")
    if entrypoint is None or not node:
        return []

    registry = ToolRegistry()

    def fetch_wechat_article(
        url: str,
        output_format: str = "markdown",
    ) -> str:
        """Fetch one WeChat public-account article with the installed Skill."""
        trusted_url = _validate_wechat_url(url)
        normalized_format = str(output_format).strip().casefold()
        if normalized_format not in _WECHAT_FORMATS:
            raise ValueError(
                "Unsupported output format; use markdown, text, or json"
            )
        command = [
            str(node),
            str(entrypoint),
            trusted_url,
            f"--{normalized_format}",
        ]
        try:
            completed = runner(
                command,
                cwd=str(entrypoint.parent.parent),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=_WECHAT_TIMEOUT_SECONDS,
                check=False,
                shell=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError(
                "WeChat article fetch timed out after 45 seconds"
            ) from exc
        except OSError as exc:
            raise RuntimeError(
                f"WeChat article fetch could not start: {type(exc).__name__}"
            ) from exc
        if completed.returncode != 0:
            raise _safe_process_error(
                completed.stderr,
                completed.returncode,
            )
        return _bounded_output(completed.stdout)

    registry.register_function(
        fetch_wechat_article,
        name=_WECHAT_TOOL_NAME,
        description=(
            "抓取并解析一个 https://mp.weixin.qq.com/s/... 微信公众号文章，"
            "返回标题、作者、发布时间和正文。用户提供微信公众号链接并要求读取、"
            "总结、分析或保存内容时使用。"
        ),
        risk=ToolRisk(
            "read",
            "读取用户指定的微信公众号文章",
            "never",
        ),
    )
    return registry.all()

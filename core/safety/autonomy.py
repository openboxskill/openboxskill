"""Deterministic planning and verification for bounded autonomous runs."""

from __future__ import annotations

import re
from typing import Any

from core.execution import build_execution_contract
from core.execution_intent import ACTION_MARKERS as EXECUTION_ACTION_MARKERS
from core.execution_intent import analyze_execution_intent

ACTION_MARKERS = EXECUTION_ACTION_MARKERS

CONTINUATION_MARKERS = (
    "我验收一下",
    "我先确认",
    "我再确认",
    "我继续检查",
    "我继续处理",
    "接下来我会",
    "下一步我会",
)


def _promises_more_work(result: dict[str, Any]) -> bool:
    """Return whether the public answer is only announcing a next action."""
    content = str(result.get("result") or "").strip()
    if any(marker in content for marker in CONTINUATION_MARKERS):
        return True
    if len(content) > 120:
        return False
    return bool(
        re.match(
            r"^(?:我)?(?:再|继续|接着|然后|现在|先)"
            r"(?:读|看|查|检查|确认|核对|测试|验证|处理|修复|分析|整理|执行)",
            content,
        )
    )


def build_execution_plan(request: str, task_type: str) -> dict[str, Any]:
    """Create a compact, auditable plan without another model call."""
    normalized = request.casefold()
    signals = analyze_execution_intent(request)
    contract = build_execution_contract(request, task_type)
    requires_tools = (
        task_type in {"coding", "automation"}
        and (
            signals.requires_action
            or any(marker in normalized for marker in ("读取", "审查", "检查"))
        )
        and not (
            "不要执行任何命令" in normalized
            and not any(marker in normalized for marker in ("读取", "审查", "检查"))
        )
    )
    required_tool = signals.delegation_tools[0] if signals.delegation_tools else None
    if not requires_tools:
        evidence_tools = []
    elif signals.read_only:
        evidence_tools = [
            tool_name
            for tool_name in (
                "read_workspace_file",
                "list_workspace_files",
                "read_web_page",
                "read_tool_output",
            )
            if tool_name in contract.allowed_tools
        ]
    elif required_tool and required_tool in contract.allowed_tools:
        evidence_tools = [required_tool]
    else:
        evidence_tools = [
            tool_name
            for tool_name in contract.allowed_tools
            if tool_name
            not in {
                "list_workspace_files",
                "read_workspace_file",
                "read_web_page",
                "read_tool_output",
                "get_cursor_cloud_usage",
            }
        ]
        if not evidence_tools and "read_workspace_file" in contract.allowed_tools:
            evidence_tools = ["read_workspace_file"]
    steps = ["理解目标和约束", "选择执行路径"]
    if task_type in {"research", "analysis"}:
        steps.extend(["检索并交叉检查信息", "形成结论"])
    elif task_type == "writing":
        steps.extend(["生成可直接使用的成品", "检查风格与完整性"])
    elif task_type in {"coding", "automation"}:
        steps.extend(["检查现状并调用工具执行", "运行验证并修正失败"])
    else:
        steps.append("直接回应并保持上下文连续")
    return {
        "goal": request,
        "steps": steps,
        "requires_tools": requires_tools,
        "evidence_tools": evidence_tools,
        "execution_contract": contract.to_dict(),
        "max_iterations": 3,
    }


def verify_execution(
    plan: dict[str, Any],
    result: dict[str, Any],
    iteration: int,
) -> dict[str, Any]:
    """Decide whether evidence is sufficient or another attempt is required."""
    trace = list(result.get("tool_trace") or [])
    failures = [item for item in trace if not item.get("success")]
    successful_tools = {
        str(item.get("name")) for item in trace if item.get("success")
    }
    max_iterations = int(plan.get("max_iterations", 1))
    if result.get("mode") == "local":
        return {
            "status": "complete",
            "reason": "本地回退模式已生成结果",
            "retry": False,
        }
    if _promises_more_work(result):
        if iteration < max_iterations:
            return {
                "status": "retry",
                "reason": (
                    "回复只宣布了还要验收、检查或继续处理，实际工作尚未完成；"
                    "不要结束本轮，立即执行该动作并给出结果证据"
                ),
                "retry": True,
            }
        return {
            "status": "incomplete",
            "reason": "达到最大尝试次数，但回复仍停留在宣布下一步，未给出实际结果",
            "retry": False,
        }
    if failures and iteration < max_iterations:
        names = ", ".join(str(item.get("name", "tool")) for item in failures)
        return {
            "status": "retry",
            "reason": f"工具执行失败：{names}；分析错误并换方案继续",
            "retry": True,
        }
    if plan.get("requires_tools") and not trace and iteration < max_iterations:
        return {
            "status": "retry",
            "reason": "任务要求实际执行，但本轮没有工具证据；必须调用可用工具完成并验证",
            "retry": True,
        }
    required_evidence = set(plan.get("evidence_tools") or [])
    if (
        plan.get("requires_tools")
        and required_evidence
        and not successful_tools.intersection(required_evidence)
        and iteration < max_iterations
    ):
        expected = "、".join(sorted(required_evidence))
        return {
            "status": "retry",
            "reason": (
                f"只有检查或准备动作，尚无完成目标的执行证据；"
                f"本轮必须成功调用其中之一：{expected}"
            ),
            "retry": True,
        }
    if failures:
        return {
            "status": "incomplete",
            "reason": "已达到最大尝试次数，仍有工具执行失败",
            "retry": False,
        }
    if (
        plan.get("requires_tools")
        and required_evidence
        and not successful_tools.intersection(required_evidence)
    ):
        return {
            "status": "incomplete",
            "reason": "达到最大尝试次数，但仍只有检查动作，没有目标执行证据",
            "retry": False,
        }
    return {
        "status": "complete",
        "reason": "执行结果和工具证据满足当前计划",
        "retry": False,
    }

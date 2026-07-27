"""Execution and automation Agent."""

from __future__ import annotations

from core.agent import BaseAgent
from core.prompts import load_agent_prompt


class WorkAgent(BaseAgent):
    """Handles coding, execution planning, automation, and tool orchestration."""

    def __init__(
        self,
        model=None,
        model_provider: str = "local",
        tools=None,
        usage=None,
        tool_output_store=None,
    ) -> None:
        super().__init__(
            name="work_agent",
            role="工作执行Agent",
            system_prompt=load_agent_prompt(
                "work_agent",
                (
                    "你负责代码、执行和自动化任务。优先给出能马上使用的结果，"
                    "需要操作时再说明关键步骤、依赖和验证方法，避免写成项目汇报。"
                    "判断能力时以当前绑定的工具列表为准；看到文件、命令、Codex 或 "
                    "Factory Droid、Kimi Code 或 Cursor Cloud 工具时，"
                    "不得声称这些能力不存在。用户明确要求动手时应实际调用工具。"
                    "直接推进低风险、已授权操作；删除、任意命令、外部写操作等高风险"
                    "动作必须经过运行时审批。审批被拒绝时换安全路径或说明阻塞，"
                    "不得反复请求同一操作。"
                ),
            ),
            model=model,
            model_provider=model_provider,
            tools=tools or [],
            usage=usage,
            tool_output_store=tool_output_store,
        )

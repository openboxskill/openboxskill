"""Build the trusted tool set exposed to Bigbox Agents."""

from __future__ import annotations

from langchain_core.tools import BaseTool

from capabilities.manager import CapabilityManager
from config.settings import Settings
from core.execution.tool_output_store import ToolOutputStore
from tools.api_tool import ExternalAPITool
from tools.codex_tool import CodexTool
from tools.cursor_cloud_tool import CursorCloudTool
from tools.factory_tool import FactoryDroidTool
from tools.file_tool import FileTool
from tools.kimi_tool import KimiCodeTool
from tools.registry import ToolRegistry
from tools.risk import ToolRisk
from tools.web_tool import read_web_page
from tools.workspace_tool import ProjectCommandTool


def _kimi_risk(arguments: dict[str, object]) -> ToolRisk:
    """Treat anything other than an explicit false value as edit-capable."""
    allow_edits = arguments.get("allow_edits", False)
    explicitly_false = allow_edits is False or allow_edits is None
    if isinstance(allow_edits, str):
        explicitly_false = allow_edits.strip().casefold() in {
            "",
            "0",
            "false",
            "no",
            "off",
        }
    if explicitly_false:
        return ToolRisk(
            "execute",
            "调用本机 Kimi Code 执行只读分析",
            "conditional",
        )
    return ToolRisk(
        "destructive",
        "允许 Kimi Code 修改本地项目",
        "always",
    )


def build_agent_tools(
    settings: Settings,
    *,
    tool_output_store: ToolOutputStore | None = None,
) -> list[BaseTool]:
    """Create tools available under the current local configuration."""
    registry = ToolRegistry()
    registry.register_function(
        read_web_page,
        name="read_web_page",
        description=(
            "读取用户提供的公开 http/https 网页并返回正文。"
            "当用户给出外部链接并要求阅读、总结或分析时使用。"
        ),
        risk=ToolRisk("read", "读取公开网页", "never"),
    )
    if tool_output_store is not None:

        def read_tool_output(
            reference_id: str,
            offset_tokens: int = 0,
            limit_tokens: int = 800,
        ) -> str:
            """Read one bounded page from an opaque long tool-output reference."""
            if limit_tokens > 1_600:
                raise ValueError("limit_tokens cannot exceed 1600")
            return tool_output_store.read(
                reference_id,
                offset_tokens,
                limit_tokens,
            )

        registry.register_function(
            read_tool_output,
            name="read_tool_output",
            description=(
                "按 opaque reference id 分页读取已外置的长工具结果。"
                "reference 必须是 toolout_<uuid>，不是文件路径；默认读取 800 token。"
            ),
            risk=ToolRisk("read", "分页读取本轮长工具结果", "never"),
        )
    if settings.n8n_webhook_url:
        client = ExternalAPITool(
            settings.n8n_webhook_url,
            api_key=settings.n8n_api_key,
        )

        def call_n8n_webhook(instruction: str) -> object:
            """Send an instruction to the configured n8n workflow."""
            return client.post("", {"instruction": instruction})

        registry.register_function(
            call_n8n_webhook,
            name="call_n8n_webhook",
            description=(
                "调用已经在 Bigbox .env 中配置的 n8n Webhook 工作流。"
                "适合自动化、第三方服务编排和跨系统任务。"
            ),
            risk=ToolRisk(
                "execute",
                "触发外部 n8n 自动化工作流",
                "always",
                external_side_effect=True,
            ),
        )
    return registry.all()


def build_workspace_tools(
    settings: Settings,
    *,
    capability_manager: CapabilityManager | None = None,
) -> list[BaseTool]:
    """Create file, command, and Codex tools reserved for Work Agent."""
    registry = ToolRegistry()
    permissions = (
        capability_manager
        or CapabilityManager()
    ).snapshot()["permissions"]
    workspace = settings.resolved_agent_workspace
    authorized_roots = [
        workspace,
        *permissions["roots"],
    ]
    files = FileTool(
        workspace,
        allowed_roots=authorized_roots,
    )
    registry.register_function(
        files.list_files,
        name="list_workspace_files",
        description="列出已授权目录中的文件。支持绝对路径；不会显示 .env、.git 或运行时会话数据。",
        risk=ToolRisk("read", "列出已授权目录中的文件", "never"),
    )
    registry.register_function(
        files.read_text,
        name="read_workspace_file",
        description="读取已授权目录内的 UTF-8 文本文件，不能读取密钥和运行时状态。",
        risk=ToolRisk("read", "读取已授权目录内的文本文件", "never"),
    )
    registry.register_function(
        files.write_text,
        name="write_workspace_file",
        description=(
            "在已授权目录内创建或修改文本文件。"
            "仅当用户明确要求写入或修改文件时调用；授权不明确时会触发运行时审批。"
        ),
        risk=ToolRisk("write", "创建或修改本地文本文件", "conditional"),
    )
    registry.register_function(
        files.delete_path,
        name="delete_workspace_path",
        description=(
            "删除一个已授权目录中的明确文件或目录。目录递归删除必须传 recursive=true；"
            "不能删除授权根目录、工作区根目录、密钥或运行时状态；该操作会触发用户审批。"
        ),
        risk=ToolRisk("destructive", "删除本地文件或目录", "always"),
    )
    if settings.enable_command_tools and permissions["command_mode"] != "off":
        commands = ProjectCommandTool(
            workspace,
            allowed_roots=authorized_roots,
            mode=permissions["command_mode"],
        )
        registry.register_function(
            commands.run,
            name="run_project_command",
            description=(
                "在已授权目录运行命令。受控模式支持 Python 项目脚本、"
                "pytest/ruff/compileall 和只读 git；完整模式支持任意程序参数。"
                "仅当用户明确要求执行、测试或验证时调用；完整模式始终需要运行时审批。"
            ),
            risk=(
                ToolRisk("destructive", "以完整权限运行本地命令", "always")
                if permissions["command_mode"] == "full"
                else ToolRisk("execute", "运行受控的本地项目命令", "conditional")
            ),
        )
    if settings.enable_codex_tool and CodexTool.is_available():
        codex = CodexTool(workspace, allowed_roots=authorized_roots)
        registry.register_function(
            codex.execute,
            name="delegate_to_codex",
            description=(
                "把用户明确要求委托的编码、代码审查或项目修改任务交给本机 Codex CLI。"
                "Codex 在 workspace-write 沙箱中运行。操作其他项目时必须通过 "
                "working_directory 传入该项目的绝对路径；授权不明确时会触发运行时审批。"
            ),
            risk=ToolRisk("execute", "委托本机 Codex 执行项目任务", "conditional"),
        )
    if settings.enable_factory_tool and FactoryDroidTool.is_available():
        factory = FactoryDroidTool(
            workspace,
            api_key=settings.factory_api_key,
            model=settings.factory_model,
            autonomy=settings.factory_autonomy,
        )
        registry.register_function(
            factory.execute,
            name="delegate_to_factory_droid",
            description=(
                "把用户明确要求委托的编码、审查或项目修改任务交给本机 Factory Droid CLI。"
                "默认使用 auto low，不会绕过 Factory 权限保护；授权不明确时会触发运行时审批。"
            ),
            risk=ToolRisk(
                "execute",
                "委托本机 Factory Droid 执行项目任务",
                "conditional",
            ),
        )
    if settings.enable_kimi_tool and KimiCodeTool.is_available():
        kimi = KimiCodeTool(
            workspace,
            model=settings.kimi_model,
        )
        registry.register_function(
            kimi.execute,
            name="delegate_to_kimi_code",
            description=(
                "把编码、代码审查或项目任务交给本机 Kimi Code CLI。"
                "默认 allow_edits=false，不开启自动授权；"
                "仅当用户明确要求修改项目时才可传 allow_edits=true，且修改始终需要运行时审批。"
            ),
            risk=_kimi_risk,
        )
    if settings.enable_cursor_cloud_tool and settings.cursor_api_key:
        cursor = CursorCloudTool(
            settings.cursor_api_key,
            base_url=settings.cursor_base_url,
            default_model=settings.cursor_model,
        )
        registry.register_function(
            cursor.create_agent,
            name="delegate_to_cursor_cloud",
            description=(
                "在用户明确要求时，为指定 GitHub 仓库创建 Cursor Cloud Agent。"
                "这是始终需要运行时审批的云端写操作；必须提供仓库 URL，默认不自动创建 PR。"
            ),
            risk=ToolRisk(
                "destructive",
                "创建可修改远程仓库的 Cursor Cloud Agent",
                "always",
                external_side_effect=True,
            ),
        )
        registry.register_function(
            cursor.get_usage,
            name="get_cursor_cloud_usage",
            description="查询指定 Cursor Cloud Agent 或 Run 的官方 Token 用量。",
            risk=ToolRisk(
                "read",
                "查询 Cursor Cloud Agent 用量",
                "never",
                external_side_effect=True,
            ),
        )
    return registry.all()
